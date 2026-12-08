/* SPDX-License-Identifier: MIT */
#define _GNU_SOURCE
#define PCRE2_CODE_UNIT_WIDTH 8
#include "search.h"
#include "remote.h"
#include <ghostty/vt/unicode.h>
#include <stdio.h>
#include <pcre2.h>
#include <dlfcn.h>
#include <errno.h>
#include <unistd.h>
#include <stdlib.h>
#include <string.h>

bool bt_search_trigger(const SDL_Event *e) {
    return (e->type==SDL_KEYDOWN || e->type==SDL_KEYUP) &&
        (e->key.keysym.sym==SDLK_f || e->key.keysym.sym==SDLK_SLASH || e->key.keysym.sym==SDLK_h || e->key.keysym.sym==SDLK_g) && (e->key.keysym.mod&KMOD_CTRL) &&
        (e->key.keysym.mod&KMOD_SHIFT) && !(e->key.keysym.mod&(KMOD_ALT|KMOD_GUI|KMOD_MODE));
}
static void locate(BtSearch *s) {
    s->top=s->count?s->matches[s->current].start:0;
    while(s->top && s->text[s->top-1]!='\n') --s->top;
    /* Keep two preceding logical lines as context. */
    for(unsigned i=0;i<(s->view.rows>5?2:0) && s->top;++i) {
        --s->top;
        while(s->top && s->text[s->top-1]!='\n') --s->top;
    }
    s->dirty=true;
}
typedef struct { uint64_t deadline; unsigned checks; } SearchBudget;
static int regex_budget(pcre2_callout_block *block, void *data) {
    (void)block;
    SearchBudget *budget=data;
    return !(++budget->checks&255u) && bt_millis()>budget->deadline?PCRE2_ERROR_CALLOUT:0;
}
static void find(BtSearch *s) {
    free(s->matches); s->matches=NULL; s->count=0; s->current=0;
    size_t capacity=0, at=0, bytes=s->text?strlen(s->text):0;
    SearchBudget budget={.deadline=bt_millis()+3000};
    pcre2_code *pattern=NULL;
    pcre2_match_data *match=NULL;
    pcre2_match_context *context=NULL;
    if(s->text) s->status[0]=0;
    if(!s->text || !s->query[0]) { locate(s); return; }
    if(s->regex || s->insensitive) {
        int error=0; PCRE2_SIZE offset=0;
        uint32_t flags=PCRE2_UTF | (s->insensitive?PCRE2_CASELESS:0) |
            (s->regex?PCRE2_MULTILINE|PCRE2_UCP|PCRE2_AUTO_CALLOUT:PCRE2_LITERAL);
        pattern=pcre2_compile((PCRE2_SPTR)s->query,PCRE2_ZERO_TERMINATED,flags,&error,&offset,NULL);
        if(!pattern) {
            snprintf(s->status,sizeof(s->status),"Invalid pattern at byte %zu",(size_t)offset);
            locate(s); return;
        }
        match=pcre2_match_data_create_from_pattern(pattern,NULL);
        context=pcre2_match_context_create(NULL);
        if(!match || !context) { snprintf(s->status,sizeof(s->status),"Search allocation failed"); goto done; }
        pcre2_set_callout(context,regex_budget,&budget);
        pcre2_set_match_limit(context,100000);
        pcre2_set_depth_limit(context,256);
        pcre2_set_heap_limit(context,8192);
    }
    /* PCRE2 checks the pattern and the whole UTF-8 subject on the first match.
     * For a single ASCII alphanumeric regex, a subsequent equal byte at the
     * cursor is already a complete match. Leave scans across gaps to PCRE2
     * so its callout deadline still applies. */
    unsigned char c=(unsigned char)s->query[0];
    bool single_literal=s->regex && !s->insensitive && !s->query[1] &&
        ((c>='a' && c<='z') || (c>='A' && c<='Z') || (c>='0' && c<='9'));
    while(at<=bytes) {
        if(s->count && !(s->count&255u) && bt_millis()>budget.deadline) { snprintf(s->status,sizeof(s->status),"Search time limit; refine query"); break; }
        size_t start,length;
        if(single_literal && at && (unsigned char)s->text[at]==c) {
            start=at; length=1;
        } else if(pattern) {
            int rc=pcre2_match(pattern,(PCRE2_SPTR)s->text,bytes,at,at?PCRE2_NO_UTF_CHECK:0,match,context);
            if(rc==PCRE2_ERROR_NOMATCH) break;
            if(rc<0) { snprintf(s->status,sizeof(s->status),"Pattern evaluation stopped (%d)",rc); break; }
            PCRE2_SIZE *span=pcre2_get_ovector_pointer(match);
            start=span[0]; length=span[1]-span[0];
        } else {
            char *p=strstr(s->text+at,s->query);
            if(!p) break;
            start=(size_t)(p-s->text); length=strlen(s->query);
        }
        if(s->count==1000000) { snprintf(s->status,sizeof(s->status),"First 1000000 matches (result limit)"); break; }
        if(s->count==capacity) {
            size_t next=capacity?capacity*2:128;
            BtSearchMatch *m=realloc(s->matches,next*sizeof(*m));
            if(!m) { snprintf(s->status,sizeof(s->status),"Not enough memory for all results"); break; }
            s->matches=m; capacity=next;
        }
        s->matches[s->count++]=(BtSearchMatch){start,length};
        if(start==bytes) break;
        /* Advance one Unicode codepoint: overlaps and zero-width matches both
         * make progress without sending PCRE2 a continuation-byte offset. */
        at=start+1;
        while(at<bytes && ((unsigned char)s->text[at]&0xc0)==0x80) ++at;
    }
done:
    pcre2_match_context_free(context); pcre2_match_data_free(match); pcre2_code_free(pattern);
    locate(s);
}
void bt_search_close(BtSearch *s, BtSession *owner) {
    if(s->ticket) bt_remote_text_cancel(owner,s->ticket);
    if(s->seed_ticket) bt_remote_text_cancel(owner,s->seed_ticket);
    if(s->pager_file[0]) unlink(s->pager_file);
    free(s->text); free(s->matches);
    bt_session_close(&s->view);
    *s=(BtSearch){.view={.master=-1,.control=-1,.status=-1}};
}
static void append(BtSearch *, const char *);
int bt_search_open_mode(BtSearch *s, BtSession *owner, bool selection, bool pager, unsigned flags) {
    if(!flags) flags=pager?BT_TEXT_ANSI:BT_TEXT_UNWRAP;
    *s=(BtSearch){.active=true,.dirty=true,.pager_requested=pager,.view={.master=-1,.control=-1,.status=-1,.rows=owner->rows}};
    if(pager) flags |= BT_TEXT_PAGER;
    if(owner->remote) {
        if(bt_remote_search_start_flags(owner,flags,&s->ticket))
            snprintf(s->status,sizeof(s->status),"Snapshot unavailable");
        else snprintf(s->status,sizeof(s->status),"Loading snapshot...");
    } else {
        size_t length=0; s->text=bt_session_text(owner,flags,&length);
        if(!s->text) snprintf(s->status,sizeof(s->status),"Snapshot unavailable");
    }
    if(selection) {
        if(owner->remote) (void)bt_remote_text_start(owner,BT_TEXT_SELECTION,BT_CLIPBOARD_LIMIT,&s->seed_ticket);
        else {
            size_t length=0; char *text=bt_session_text(owner,BT_TEXT_SELECTION,&length);
            if(text) append(s,text);
            free(text);
        }
    }
    return 0;
}
int bt_search_open(BtSearch *s, BtSession *owner, bool selection) {
    return bt_search_open_mode(s,owner,selection,false,0);
}
extern char **environ;
static int start_pager(BtSearch *s, BtSession *owner) {
    Dl_info info; char module[4096], helper[4096], script[4096];
    if(!dladdr((void *)start_pager,&info) || !realpath(info.dli_fname,module)) return -1;
    char *slash=strrchr(module,'/'); if(!slash) return -1; *slash=0;
    if(snprintf(helper,sizeof(helper),"%s/batty-session",module)>=(int)sizeof(helper) ||
       snprintf(script,sizeof(script),"%s/../tools/scrollback_pager.py",module)>=(int)sizeof(script)) return -1;
    const char *tmp=getenv("TMPDIR"); if(!tmp || !*tmp) tmp="/tmp";
    if(snprintf(s->pager_file,sizeof(s->pager_file),"%s/batty-pager-XXXXXX",tmp)>=(int)sizeof(s->pager_file)) { s->pager_file[0]=0; return -1; }
    int fd=mkstemp(s->pager_file); if(fd<0) { s->pager_file[0]=0; return -1; }
    size_t at=0, length=strlen(s->text);
    while(at<length) {
        ssize_t n=write(fd,s->text+at,length-at);
        if(n<0 && errno==EINTR) continue;
        if(n<=0) { close(fd); return -1; }
        at+=(size_t)n;
    }
    close(fd);
    bt_session_close(&s->view);
    char child[32],peer[32];
    snprintf(child,sizeof(child),"%d",owner->exited?0:owner->child);
    snprintf(peer,sizeof(peer),"%d",owner->remote?bt_remote_peer_pid(owner):owner->supervisor);
    char query_arg[sizeof("--query=") - 1 + sizeof(s->query)];
    snprintf(query_arg,sizeof(query_arg),"--query=%s",s->query);
    char *argv[]={"python3",script,"--file",s->pager_file,query_arg,
                  "--child",child,"--owner",peer,owner->remote?"--state-peer":NULL,NULL};
    if(bt_session_open(&s->view,helper,argv,environ,owner->cols,owner->rows,owner->cell_width,owner->cell_height)) return -1;
    s->pager=true; free(s->text); s->text=NULL;
    return 0;
}
void bt_search_poll(BtSearch *s, BtSession *owner) {
    if(s->seed_ticket) {
        size_t length=0; char *text=NULL;
        int rc=bt_remote_text_take(owner,s->seed_ticket,&text,&length);
        if(rc!=1) {
            s->seed_ticket=0;
            if(!rc && !s->edited && text) append(s,text);
            free(text);
        }
    }
    if(s->pager) {
        if(bt_session_pump(&s->view,0)) snprintf(s->status,sizeof(s->status),"Pager failed");
        if(s->view.done && s->view.exit_status && !s->pager_failed) {
            char message[128];
            int length=snprintf(message,sizeof(message),"\r\nPager exited (%d). Escape returns to the pane.\r\n",s->view.exit_status);
            ghostty_terminal_vt_write(s->view.terminal,(const uint8_t *)message,(size_t)length);
            s->pager_failed=true; s->dirty=true;
        }
        return;
    }
    if(s->active && !s->pager_requested && !s->ticket &&
       (s->refresh || (s->live && bt_millis()>=s->next_refresh))) {
        s->refresh=false; s->next_refresh=bt_millis()+1000;
        if(owner->remote) {
            if(bt_remote_search_start(owner,&s->ticket)) snprintf(s->status,sizeof(s->status),"Refresh unavailable");
        } else {
            size_t length=0; char *text=bt_session_text(owner,BT_TEXT_UNWRAP,&length);
            if(text) { size_t current=s->current; free(s->text); s->text=text; find(s);
                if(s->count) s->current=current<s->count?current:s->count-1;
                locate(s);
            } else snprintf(s->status,sizeof(s->status),"Refresh unavailable");
            s->dirty=true;
        }
    }
    if(s->ticket) {
        size_t length=0; char *text=NULL;
        int rc=bt_remote_text_take(owner,s->ticket,&text,&length);
        if(rc==1) return;
        s->ticket=0;
        if(rc) { snprintf(s->status,sizeof(s->status),"Snapshot unavailable (capture failed)"); s->dirty=true; }
        else {
            size_t current=s->current; free(s->text); s->text=text;
            if(!s->pager_requested) { find(s); if(s->count) s->current=current<s->count?current:s->count-1; locate(s); }
        }
    }
    if(s->pager_requested && s->text && !s->seed_ticket) {
        if(start_pager(s,owner)) {
            s->pager_requested=false;
            snprintf(s->status,sizeof(s->status),"Could not start pager"); s->dirty=true;
        }
    }
}

static void append(BtSearch *s, const char *text) {
    size_t n=strlen(s->query);
    for(const unsigned char *p=(const unsigned char *)text;*p;) {
        size_t bytes=*p<0x80?1:(*p<0xe0?2:(*p<0xf0?3:4));
        if(strnlen((const char *)p,bytes)<bytes || n+bytes>=sizeof(s->query)) break;
        if(*p>=32 && *p!=127) { memcpy(s->query+n,p,bytes); n+=bytes; }
        p+=bytes;
    }
    s->query[n]=0; find(s);
}
static void scroll(BtSearch *s, int lines) {
    if(!s->text) return;
    while(lines>0 && s->text[s->top]) {
        while(s->text[s->top] && s->text[s->top]!='\n') ++s->top;
        if(s->text[s->top]) ++s->top;
        --lines;
    }
    while(lines<0 && s->top) {
        --s->top;
        while(s->top && s->text[s->top-1]!='\n') --s->top;
        ++lines;
    }
    s->dirty=true;
}
void bt_search_event(BtSearch *s, const SDL_Event *e) {
    if(e->type==SDL_TEXTINPUT) { s->composing=false; s->edited=true; append(s,e->text.text); return; }
    if(s->composing) return;
    int direction=0;
    if(e->type==SDL_KEYDOWN) {
        SDL_Keycode key=e->key.keysym.sym; unsigned mod=e->key.keysym.mod;
        if(key==SDLK_F5) { s->refresh=true; s->dirty=true; }
        else if(key==SDLK_l && (mod&KMOD_ALT)) { s->live=!s->live; s->refresh=s->live; s->dirty=true; }
        else if(key==SDLK_r && (mod&KMOD_ALT)) { s->regex=!s->regex; find(s); }
        else if(key==SDLK_i && (mod&KMOD_ALT)) { s->insensitive=!s->insensitive; find(s); }
        else if(key==SDLK_BACKSPACE) {
            s->edited=true;
            size_t n=strlen(s->query);
            if(n) { do { --n; } while(n && ((unsigned char)s->query[n]&0xc0)==0x80); s->query[n]=0; find(s); }
        } else if(key==SDLK_u && (mod&KMOD_CTRL)) { s->edited=true; s->query[0]=0; find(s); }
        else if(key==SDLK_v && (mod&KMOD_CTRL)) {
            s->edited=true;
            char *text=SDL_GetClipboardText(); if(text) append(s,text); SDL_free(text);
        } else if(key==SDLK_c && (mod&KMOD_CTRL) && s->count) {
            size_t start=s->matches[s->current].start,end=start;
            while(start && s->text[start-1]!='\n') --start;
            while(s->text[end] && s->text[end]!='\n') ++end;
            char *line=strndup(s->text+start,end-start);
            if(line) SDL_SetClipboardText(line);
            free(line);
        } else if(key==SDLK_RETURN || key==SDLK_KP_ENTER || key==SDLK_F3) direction=(mod&KMOD_SHIFT)?-1:1;
        else if(key==SDLK_DOWN) direction=1;
        else if(key==SDLK_UP) direction=-1;
        else if(key==SDLK_HOME && s->count) { s->current=0; locate(s); }
        else if(key==SDLK_END && s->count) { s->current=s->count-1; locate(s); }
        else if(key==SDLK_PAGEUP || key==SDLK_PAGEDOWN) scroll(s,(key==SDLK_PAGEUP?-1:1)*(int)(s->view.rows>3?s->view.rows-3:1));
    } else if(e->type==SDL_MOUSEWHEEL) scroll(s,e->wheel.y>0?-3:(e->wheel.y<0?3:0));
    if(direction && s->count) {
        s->current=direction>0?(s->current+1)%s->count:(s->current?s->current-1:s->count-1);
        locate(s);
    }
}
static void write_text(BtSearch *s, const char *text) {
    ghostty_terminal_vt_write(s->view.terminal,(const uint8_t *)text,strlen(text));
}
/* Segment only a bounded visible prefix, so a multi-megabyte logical line
 * cannot monopolize rendering. Cell widths use the terminal's grapheme rules. */
static void write_line(BtSearch *s, const char *text, size_t bytes, size_t selected, size_t length) {
    uint32_t points[4096]; size_t offsets[4097];
    size_t count=0,at=0;
    while(at<bytes && count<4096) {
        offsets[count]=at;
        unsigned char lead=(unsigned char)text[at];
        unsigned n=lead<0x80?1:(lead<0xe0?2:(lead<0xf0?3:4));
        uint32_t cp=lead & (n==1?127:(n==2?31:(n==3?15:7)));
        bool valid=lead<0x80 || (lead>=0xc2 && lead<=0xf4);
        if(at+n>bytes) valid=false;
        for(unsigned i=1;i<n && valid;++i) {
            unsigned char c=(unsigned char)text[at+i];
            if((c&0xc0)!=0x80) valid=false;
            else cp=(cp<<6)|(c&63);
        }
        if(!valid) { n=1; cp=0xfffd; }
        points[count++]=cp; at+=n;
    }
    offsets[count]=at;
    unsigned columns=0;
    for(size_t i=0;i<count;) {
        uint8_t width=0;
        size_t n=ghostty_unicode_grapheme_width(points+i,count-i,&width);
        if(!n || columns+width>s->view.cols) break;
        bool highlight=selected!=SIZE_MAX && offsets[i]<selected+length && offsets[i+n]>selected;
        write_text(s,highlight?"\033[30;103m":"\033[0m");
        if(points[i]<32 || (points[i]>=127 && points[i]<160) || points[i]==0xfffd)
            write_text(s,"?");
        else ghostty_terminal_vt_write(s->view.terminal,(const uint8_t *)text+offsets[i],offsets[i+n]-offsets[i]);
        columns+=width; i+=n;
    }
    write_text(s,"\033[0m");
}
BtSession *bt_search_view(BtSearch *s, BtSession *owner) {
    if(!s->active) return owner;
    if(s->pager) {
        if(s->view.cols!=owner->cols || s->view.rows!=owner->rows || s->view.cell_width!=owner->cell_width || s->view.cell_height!=owner->cell_height)
            (void)bt_session_resize(&s->view,owner->cols,owner->rows,owner->cell_width,owner->cell_height);
        return &s->view;
    }
    if(!s->view.terminal || s->view.cols!=owner->cols || s->view.rows!=owner->rows) {
        bt_session_close(&s->view);
        s->view=(BtSession){.master=-1,.control=-1,.status=-1,.cols=owner->cols,.rows=owner->rows,
            .cell_width=owner->cell_width,.cell_height=owner->cell_height};
        if(ghostty_terminal_new(NULL,&s->view.terminal,owner->cols,owner->rows)!=GHOSTTY_SUCCESS) return owner;
        s->dirty=true;
    }
    s->view.cell_width=owner->cell_width; s->view.cell_height=owner->cell_height;
    if(!s->dirty) return &s->view;
    s->dirty=false;
    write_text(s,"\033[0m\033[2J\033[H\033[?25l\033[?7l");
    char prompt[sizeof(s->query)+16]; snprintf(prompt,sizeof(prompt),"Search: %s",s->query);
    write_line(s,prompt,strlen(prompt),SIZE_MAX,0);
    uint16_t query_x=0;
    ghostty_terminal_get(s->view.terminal,GHOSTTY_TERMINAL_DATA_CURSOR_X,&query_x);
    char status[256];
    snprintf(status,sizeof(status),"\r\n%zu/%zu %s %s %s %s",
        s->count?s->current+1:0,s->count,s->regex?"regex":"literal",s->insensitive?"ignore-case":"case",s->live?"live":"snapshot",s->status[0]?s->status:(s->count?"":(s->query[0]?"No matches":"Type to search scrollback")));
    if(owner->rows>1) { write_text(s,"\r\n"); write_line(s,status+2,strlen(status+2),SIZE_MAX,0); }
    if(owner->rows>3) {
        const char *help="Enter: next  Shift: prev  Esc: close";
        write_text(s,"\r\n"); write_line(s,help,strlen(help),SIZE_MAX,0);
    }
    if(owner->rows>2) write_text(s,"\r\n");
    if(!s->text) return &s->view;
    size_t at=s->top, selected=s->count?s->matches[s->current].start:SIZE_MAX, qlen=s->count?s->matches[s->current].length:0;
    unsigned row=owner->rows>3?3:2;
    /* Pan long logical lines to the selected match without splitting UTF-8. */
    size_t line=selected;
    if(s->count) {
        while(line && s->text[line-1]!='\n') --line;
    }
    size_t pan=line;
    if(s->count && selected-line>owner->cols/2) {
        pan=selected;
        unsigned back=owner->cols/4;
        while(pan>line && back--) {
            do { --pan; } while(pan>line && ((unsigned char)s->text[pan]&0xc0)==0x80);
        }
    }
    /* Plain capture is treated as data, never as a terminal control stream. */
    while(s->text[at] && row<owner->rows) {
        if(s->count && at==line && pan>line) at=pan;
        const char *end=strchr(s->text+at,'\n');
        size_t length=end?(size_t)(end-(s->text+at)):strlen(s->text+at);
        size_t offset=selected>=at && selected-at<length?selected-at:SIZE_MAX;
        size_t highlight=qlen?qlen:1;
        if(selected!=SIZE_MAX && selected<at && selected+qlen>at) {
            offset=0; highlight=selected+qlen-at;
        }
        write_line(s,s->text+at,length,offset,highlight);
        if(!end) break;
        at=(size_t)(end-s->text)+1;
        if(++row<owner->rows) write_text(s,"\r\n");
    }
    char cursor[40]; snprintf(cursor,sizeof(cursor),"\033[1;%uH",(unsigned)query_x+1); write_text(s,cursor);
    return &s->view;
}
