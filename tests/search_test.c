/* SPDX-License-Identifier: MIT */
#define _POSIX_C_SOURCE 200809L
#include "search.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static void require(bool ok,const char *label) { if(!ok) { fprintf(stderr,"FAIL search: %s\n",label); exit(1); } }
static void key(BtSearch *s, SDL_Keycode key, unsigned mod) {
    SDL_Event e={.type=SDL_KEYDOWN}; e.key.keysym.sym=key; e.key.keysym.mod=mod; bt_search_event(s,&e);
}
static void query(BtSearch *s,const char *text) {
    key(s,SDLK_u,KMOD_CTRL);
    SDL_Event e={.type=SDL_TEXTINPUT}; snprintf(e.text.text,sizeof(e.text.text),"%s",text); bt_search_event(s,&e);
}
int main(void) {
    BtSession owner={.master=-1,.control=-1,.status=-1,.cols=80,.rows=10,.cell_width=8,.cell_height=16};
    require(ghostty_terminal_new(NULL,&owner.terminal,80,10)==GHOSTTY_SUCCESS,"owner");
    const char *initial="Alpha αβ\r\nALPHA ΑΒ\r\nfoo123 foo45\r\n";
    ghostty_terminal_vt_write(owner.terminal,(const uint8_t *)initial,strlen(initial));
    BtSearch s={0}; require(!bt_search_open(&s,&owner,false),"open");
    query(&s,"alpha"); require(s.count==0,"literal case sensitive");
    key(&s,SDLK_i,KMOD_ALT); require(s.count==2,"literal case folding");
    query(&s,"αβ"); require(s.count==2,"Unicode case folding");
    key(&s,SDLK_r,KMOD_ALT); query(&s,"foo[0-9]+");
    require(s.count==2 && s.matches[0].length==6 && s.matches[1].length==5,"variable regex spans");
    query(&s,"["); require(!s.count && strstr(s.status,"Invalid"),"invalid pattern is visible");
    query(&s,"^|$"); require(s.count && s.count<20,"zero-width progress");
    key(&s,SDLK_r,KMOD_ALT); query(&s,"later"); require(!s.count,"immutable snapshot");
    ghostty_terminal_vt_write(owner.terminal,(const uint8_t *)"later\r\n",7);
    key(&s,SDLK_F5,0); bt_search_poll(&s,&owner); require(s.count==1,"manual refresh retains query");
    key(&s,SDLK_l,KMOD_ALT);
    ghostty_terminal_vt_write(owner.terminal,(const uint8_t *)"later\r\n",7);
    s.next_refresh=0; bt_search_poll(&s,&owner); require(s.count==2,"live refresh");
    bt_search_close(&s,&owner);
    s=(BtSearch){.active=true,.view={.master=-1,.control=-1,.status=-1,.rows=10}};
    size_t bytes=128u*1024u*1024u-1;
    s.text=malloc(bytes+1); require(s.text!=NULL,"large capture allocation");
    memset(s.text,'a',bytes); memcpy(s.text+bytes-6,"NEEDLE",6); s.text[bytes]=0;
    uint64_t started=bt_millis(); query(&s,"NEEDLE");
    require(s.count==1 && s.matches[0].start==bytes-6,"near-128 MiB tail search");
    query(&s,"a"); require(s.count==1000000 && strstr(s.status,"limit"),"million-result cap");
    key(&s,SDLK_r,KMOD_ALT); require(s.count==1000000,"large regex linear progress");
    require(bt_millis()-started<15000,"large search bounded runtime");
    printf("PASS search stress: %zu bytes, million matches, %llu ms\n",bytes,(unsigned long long)(bt_millis()-started));
    free(s.text); s.text=strdup("αaaAβa");
    query(&s,"a");
    require(s.count==3 && s.matches[0].start==2 && s.matches[1].start==3 &&
            s.matches[2].start==7 && s.matches[1].length==1,"exact regex byte spans across gaps");
    key(&s,SDLK_i,KMOD_ALT);
    require(s.count==4 && s.matches[2].start==4,"single-letter regex case folding");
    key(&s,SDLK_i,KMOD_ALT);
    free(s.text); s.text=strdup("aaa\xff");
    query(&s,"a");
    require(!s.count && strstr(s.status,"stopped"),"exact regex validates entire UTF-8 subject");
    free(s.text); s.text=strdup("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa!");
    query(&s,"(*NO_AUTO_POSSESS)(a+)+$"); require(strstr(s.status,"stopped")!=NULL,"pathological regex stops at resource limit");
    bt_search_close(&s,&owner); bt_session_close(&owner);
    puts("PASS search regex, Unicode folding, invalid/zero-width patterns, refresh and resource limits");
    return 0;
}
