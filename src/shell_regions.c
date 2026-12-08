/* SPDX-License-Identifier: MIT */
#define _GNU_SOURCE
#include "shell_regions.h"
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#define REGIONS 256
#define VARIABLES 64
typedef struct { GhosttyTrackedGridRef ref; bool after; } Boundary;
typedef struct { Boundary start,end; unsigned long serial; } Region;
struct BtShellRegions {
    GhosttyTerminal terminal;
    Region regions[REGIONS];
    unsigned count;
    unsigned long serial,visited;
    unsigned var_serial;
    struct { char *name,*value; unsigned serial; } vars[VARIABLES];
};
static void boundary_free(Boundary *b) { ghostty_tracked_grid_ref_free(b->ref); *b=(Boundary){0}; }
static void region_free(Region *r) { boundary_free(&r->start); boundary_free(&r->end); }
BtShellRegions *bt_shell_regions_new(GhosttyTerminal t) {
    BtShellRegions *s=calloc(1,sizeof(*s)); if(s) s->terminal=t; return s;
}
void bt_shell_regions_free(BtShellRegions *s) {
    if(!s) return;
    for(unsigned i=0;i<s->count;++i) region_free(&s->regions[i]);
    for(unsigned i=0;i<VARIABLES;++i) { free(s->vars[i].name); free(s->vars[i].value); }
    free(s);
}
static Boundary cursor(BtShellRegions *s) {
    Boundary b={0}; uint16_t x=0,y=0;
    ghostty_terminal_get(s->terminal,GHOSTTY_TERMINAL_DATA_CURSOR_X,&x);
    ghostty_terminal_get(s->terminal,GHOSTTY_TERMINAL_DATA_CURSOR_Y,&y);
    ghostty_terminal_get(s->terminal,GHOSTTY_TERMINAL_DATA_CURSOR_PENDING_WRAP,&b.after);
    GhosttyPoint p={.tag=GHOSTTY_POINT_TAG_ACTIVE,.value.coordinate={x,y}};
    ghostty_terminal_grid_ref_track(s->terminal,p,&b.ref); return b;
}
static bool point(Boundary b, GhosttyPointCoordinate *p) {
    if(!b.ref || ghostty_tracked_grid_ref_point(b.ref,GHOSTTY_POINT_TAG_SCREEN,p)!=GHOSTTY_SUCCESS) return false;
    p->x+=b.after; return true;
}
static void finish(BtShellRegions *s) {
    if(s->count && !s->regions[s->count-1].end.ref) s->regions[s->count-1].end=cursor(s);
}
static int base64(unsigned char c) {
    const char *alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    const char *p=c?strchr(alphabet,c):NULL; return p?(int)(p-alphabet):-1;
}
static void variable(BtShellRegions *s, const char *data, size_t length) {
    const char *equals=memchr(data,'=',length);
    if(!equals) {
        for(unsigned i=0;i<VARIABLES;++i) if(s->vars[i].name && strlen(s->vars[i].name)==length && !memcmp(s->vars[i].name,data,length)) {
            free(s->vars[i].name); free(s->vars[i].value); s->vars[i].name=s->vars[i].value=NULL;
        }
        return;
    }
    if(equals==data || equals-data>255) return;
    size_t n=(size_t)(equals-data),encoded=length-n-1;
    if(encoded%4 || encoded>4096) return;
    char *value=malloc(encoded+1),*name=strndup(data,n); if(!value || !name) { free(value); free(name); return; }
    size_t at=0; unsigned acc=0,bits=0; bool padding=false;
    for(size_t i=0;i<encoded;++i) {
        unsigned char c=(unsigned char)equals[1+i];
        if(c=='=') { padding=true; continue; }
        int v=base64(c); if(v<0 || padding) goto invalid;
        acc=(acc<<6)|(unsigned)v; bits+=6;
        if(bits>=8) { bits-=8; unsigned ch=(acc>>bits)&255; if(!ch) goto invalid; value[at++]=(char)ch; }
    }
    value[at]=0;
    unsigned slot=VARIABLES;
    for(unsigned i=0;i<VARIABLES;++i) if(s->vars[i].name && !strcmp(s->vars[i].name,name)) { slot=i; break; }
    if(slot==VARIABLES) for(unsigned i=0;i<VARIABLES;++i) if(!s->vars[i].name) { slot=i; break; }
    if(slot==VARIABLES) { slot=0; for(unsigned i=1;i<VARIABLES;++i) if(s->vars[i].serial<s->vars[slot].serial) slot=i; }
    free(s->vars[slot].name); free(s->vars[slot].value);
    s->vars[slot].name=name; s->vars[slot].value=value; s->vars[slot].serial=++s->var_serial; return;
invalid:
    free(name); free(value);
}
void bt_shell_regions_osc(void *data, const char *text, size_t n) {
    BtShellRegions *s=data;
    if(!s) return;
    if(!text) {
        for(unsigned i=0;i<s->count;++i) region_free(&s->regions[i]);
        s->count=0; s->visited=0; return;
    }
    if(n>=16 && !memcmp(text,"1337;SetUserVar=",16)) { variable(s,text+16,n-16); return; }
    if(n<5 || memcmp(text,"133;",4) || (n>5 && text[5]!=';')) return;
    GhosttyTerminalScreen screen;
    if(ghostty_terminal_get(s->terminal,GHOSTTY_TERMINAL_DATA_ACTIVE_SCREEN,&screen)!=GHOSTTY_SUCCESS ||
       screen!=GHOSTTY_TERMINAL_SCREEN_PRIMARY) return;
    if(text[4]=='A' || text[4]=='D') finish(s);
    if(text[4]!='C') return;
    finish(s);
    if(s->count==REGIONS) { region_free(&s->regions[0]); memmove(s->regions,s->regions+1,(REGIONS-1)*sizeof(Region)); --s->count; }
    s->regions[s->count++]=(Region){.start=cursor(s),.serial=++s->serial};
}
static char *capture(BtShellRegions *s, Region *r, bool ansi, bool unwrap, size_t *length) {
    Boundary end=r->end; bool temporary=!end.ref; if(temporary) end=cursor(s);
    GhosttyPointCoordinate a,b;
    bool valid=point(r->start,&a) && point(end,&b);
    if(temporary) boundary_free(&end);
    if(!valid || b.y<a.y || (b.y==a.y && b.x<=a.x)) return strdup("");
    uint16_t cols=0; ghostty_terminal_get(s->terminal,GHOSTTY_TERMINAL_DATA_COLS,&cols);
    if(a.x>=cols) { a.x=0; ++a.y; }
    if(b.x) --b.x; else { if(!b.y) return strdup(""); --b.y; b.x=cols-1; }
    GhosttySelection selection=GHOSTTY_INIT_SIZED(GhosttySelection);
    GhosttyPoint pa={.tag=GHOSTTY_POINT_TAG_SCREEN,.value.coordinate=a},pb={.tag=GHOSTTY_POINT_TAG_SCREEN,.value.coordinate=b};
    if(ghostty_terminal_grid_ref(s->terminal,pa,&selection.start)!=GHOSTTY_SUCCESS ||
       ghostty_terminal_grid_ref(s->terminal,pb,&selection.end)!=GHOSTTY_SUCCESS) return strdup("");
    GhosttyFormatterTerminalOptions options=GHOSTTY_INIT_SIZED(GhosttyFormatterTerminalOptions);
    options.emit=ansi?GHOSTTY_FORMATTER_FORMAT_VT:GHOSTTY_FORMATTER_FORMAT_PLAIN;
    options.trim=true; options.unwrap=unwrap; options.selection=&selection;
    GhosttyFormatter formatter=NULL;
    if(ghostty_formatter_terminal_new(NULL,&formatter,s->terminal,options)!=GHOSTTY_SUCCESS) return NULL;
    size_t size=0; GhosttyResult rc=ghostty_formatter_format_buf(formatter,NULL,0,&size);
    char *out=NULL;
    if((rc==GHOSTTY_OUT_OF_SPACE || rc==GHOSTTY_SUCCESS) && size<128u*1024u*1024u) {
        out=malloc(size+1);
        if(out && ghostty_formatter_format_buf(formatter,(uint8_t *)out,size,&size)!=GHOSTTY_SUCCESS) { free(out); out=NULL; }
        if(out) { out[size]=0; *length=size; }
    }
    ghostty_formatter_free(formatter); return out;
}
char *bt_shell_regions_text(BtShellRegions *s, unsigned kind, bool ansi, bool unwrap, size_t *length) {
    *length=0;
    if(!s || !s->count) return strdup("");
    GhosttyTerminalScreen screen;
    ghostty_terminal_get(s->terminal,GHOSTTY_TERMINAL_DATA_ACTIVE_SCREEN,&screen);
    if(screen!=GHOSTTY_TERMINAL_SCREEN_PRIMARY) return strdup("");
    for(unsigned at=0;at<s->count;++at) {
        unsigned i=kind==1?at:s->count-1-at;
        Region *r=&s->regions[i];
        if(kind==2 && r->serial!=s->visited) continue;
        if(kind==1) { GhosttyPointCoordinate p; if(ghostty_tracked_grid_ref_point(r->start.ref,GHOSTTY_POINT_TAG_VIEWPORT,&p)!=GHOSTTY_SUCCESS) continue; }
        char *out=capture(s,r,ansi,unwrap,length);
        if(kind!=3 || !out) return out;
        bool nonempty=false; size_t plain_length=0;
        char *plain=ansi?capture(s,r,false,unwrap,&plain_length):out;
        if(plain) for(char *p=plain;*p;++p) if(!isspace((unsigned char)*p)) { nonempty=true; break; }
        if(ansi) free(plain);
        if(nonempty) return out;
        free(out); *length=0;
    }
    return strdup("");
}
int bt_shell_regions_visit(BtShellRegions *s, int delta) {
    if(!s || !s->count) return 0;
    int i=(int)s->count;
    for(unsigned n=0;n<s->count;++n) if(s->regions[n].serial==s->visited) i=(int)n;
    i+=delta; if(i<0) i=0; if(i>=(int)s->count) i=(int)s->count-1;
    GhosttyPointCoordinate position;
    if(!point(s->regions[i].start,&position)) return -1;
    GhosttyTerminalScrollViewport scroll={.tag=GHOSTTY_SCROLL_VIEWPORT_ROW,.value.row=position.y};
    ghostty_terminal_scroll_viewport(s->terminal,scroll); s->visited=s->regions[i].serial; return 0;
}
static void quote(FILE *out, const char *s) {
    fputc('"',out);
    for(const unsigned char *p=(const unsigned char *)s;*p;++p)
        if(*p<32 || *p==127) fprintf(out,"\\u%04x",*p);
        else if(*p=='"' || *p=='\\') { fputc('\\',out); fputc(*p,out); }
        else fputc(*p,out);
    fputc('"',out);
}
char *bt_shell_regions_metadata(BtShellRegions *s, bool attention, size_t *length) {
    char *out=NULL; FILE *f=open_memstream(&out,length); if(!f) return NULL;
    fprintf(f,"{\"needs_attention\":%s,\"user_vars\":{",attention?"true":"false");
    bool first=true;
    if(s) for(unsigned i=0;i<VARIABLES;++i) if(s->vars[i].name) {
        if(!first) fputc(',',f);
        first=false; quote(f,s->vars[i].name); fputc(':',f); quote(f,s->vars[i].value);
    }
    fputs("}}",f); fclose(f); return out;
}
