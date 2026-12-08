/* SPDX-License-Identifier: MIT */
/* Cursor, decoration, glyph contrast and presentation framebuffer checks. */
#define _GNU_SOURCE
#include "window.h"
#include "presentation.h"
#include "bidi.h"
#include "selection_drag.h"
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern char **environ;
static BtWindow window;
static unsigned cw,ch,width,height;
static size_t frame_bytes;
static unsigned char *pixels;
enum { PAD=8 };
static const char reset_sequence[]=
    "\033c\033]10;#ffffff\033\\\033]11;#000000\033\\\033]12;#ffffff\033\\"
    "\033[?25l\033[3;3H\033[2 q";

static void require(bool ok,const char *message) {
    if(ok) return;
    fprintf(stderr,"FAIL cursor: %s (%s; %s)\n",message,window.error,
            window.renderer?bt_renderer_error(window.renderer):"no renderer");
    free(pixels); bt_window_close(&window); exit(1);
}
static void feed(const char *text) { bt_session_feed(&window.session,text,strlen(text)); }
static void capture(BtSession *session,bool focused) {
    require(!bt_renderer_draw(window.renderer,session,true,focused),"draw cursor fixture");
    require(!bt_renderer_capture(window.renderer,"build/cursor-test.ppm"),"capture cursor fixture");
    FILE *file=fopen("build/cursor-test.ppm","rb"); require(file!=NULL,"open cursor capture");
    char magic[3]; unsigned maximum;
    require(fscanf(file,"%2s%u%u%u",magic,&width,&height,&maximum)==4 &&
            !strcmp(magic,"P6") && maximum==255 && fgetc(file)=='\n',"read cursor capture header");
    frame_bytes=(size_t)width*height*3;
    unsigned char *next=realloc(pixels,frame_bytes); require(next!=NULL,"allocate cursor pixels"); pixels=next;
    require(fread(pixels,1,frame_bytes,file)==frame_bytes && fgetc(file)==EOF && !fclose(file),
            "read cursor framebuffer");
}
static void pixel(unsigned x,unsigned y,unsigned r,unsigned g,unsigned b,const char *message) {
    require(x<width && y<height,"cursor sample inside framebuffer");
    const unsigned char *p=pixels+((size_t)y*width+x)*3;
    if(abs((int)p[0]-(int)r)>1 || abs((int)p[1]-(int)g)>1 || abs((int)p[2]-(int)b)>1) {
        fprintf(stderr,"pixel %u,%u: expected %u,%u,%u; got %u,%u,%u\n",x,y,r,g,b,p[0],p[1],p[2]);
        require(false,message);
    }
}
static void reset(void) {
    feed(reset_sequence);
}
static void blink_phase(unsigned phase) {
    uint64_t deadline=bt_millis()+1800;
    while((bt_millis()/600%2!=phase || bt_millis()%600>400) && bt_millis()<deadline) SDL_Delay(10);
    require(bt_millis()<deadline,"reach blink phase");
}
static void test_decorations(void) {
    reset();
    char command[160];
    for(unsigned style=0;style<=5;++style) {
        snprintf(command,sizeof(command),"\033[%u;3H\033[4:%u;58;2;0;255;0m        \033[0m",style+1,style);
        feed(command);
    }
    capture(&window.session,true);
    unsigned left=PAD+2*cw, span=8*cw;
    for(unsigned style=0;style<=5;++style) {
        unsigned bottom=PAD+(style+1)*ch,count=0,levels[512]={0};
        require(span<=512,"decoration fixture width");
        for(unsigned x=0;x<span;++x) for(unsigned dy=1;dy<=5;++dy) {
            size_t at=((size_t)(bottom-dy)*width+left+x)*3;
            require(pixels[at]==0 && pixels[at+2]==0,"underline keeps its explicit green color");
            if(pixels[at+1]>250) { ++count; levels[x]|=1u<<dy; }
            else require(pixels[at+1]==0,"underline gaps retain the background");
        }
        if(style==0) require(count==0,"SGR 4:0 disables underlining");
        if(style==1 || style==2) {
            require(count==span*(style==1?1:2),"single and double underline line counts");
            for(unsigned x=0;x<span;++x)
                require(levels[x]==(style==1?1u<<2:(1u<<2)|(1u<<4)),"single and double underline positions");
        } else if(style==3) {
            require(count==span,"curly underline is continuous");
            bool changed=false;
            for(unsigned x=1;x<span;++x) changed|=levels[x]!=levels[x-1];
            require(changed,"curly underline changes height");
            for(unsigned x=0;x+4<span;++x)
                require(levels[x]==levels[x+4],"curly phase continues across cell boundaries");
        } else if(style==4 || style==5) {
            require(count>0 && count<span,"dotted and dashed underlines contain gaps");
            unsigned period=style==4?4:6;
            for(unsigned x=0;x+period<span;++x)
                require(levels[x]==levels[x+period],"underline pattern continues across cell boundaries");
            unsigned marks=0;
            for(unsigned x=0;x<period;++x) marks+=levels[x]!=0;
            require(marks==(style==4?1:4),"dots and dashes have distinct lengths");
        }
    }
    reset(); feed("\033[4:2;58;5;1m \033[0m"); capture(&window.session,true);
    /* Palette index 1 is red in the default terminal palette. */
    size_t at=((size_t)(PAD+3*ch-2)*width+left)*3;
    require(pixels[at]>pixels[at+1] && pixels[at]>pixels[at+2],"palette underline color");
    reset(); feed("\033[4:3;58;2;0;255;0m\xe7\x95\x8c\033[0m"); capture(&window.session,true);
    unsigned tail_ink=0;
    for(unsigned x=left+cw;x<left+2*cw;++x) for(unsigned dy=2;dy<=4;++dy) {
        size_t offset=((size_t)(PAD+3*ch-dy)*width+x)*3;
        tail_ink+=pixels[offset+1]==255 && pixels[offset]==0 && pixels[offset+2]==0;
    }
    require(tail_ink==cw,"wide character tail continues the curly underline");
    reset(); feed("\033[4:3;8m        \033[0m"); capture(&window.session,true);
    pixel(left,PAD+3*ch-4,0,0,0,"invisible text also hides its decorations");
    reset(); feed("\033[4:1;5m        \033[0m");
    for(unsigned phase=0;phase<2;++phase) {
        blink_phase(phase); capture(&window.session,true);
        pixel(left,PAD+3*ch-2,phase?0:255,phase?0:255,phase?0:255,"underline follows text blinking");
    }
    puts("PASS decorations single, double, curly, dotted, dashed, RGB/palette colors, wide tails and visibility");
}
static void test_shapes(void) {
    const struct { const char *mode; unsigned style; } shapes[]={
        {"\033[2 q",0},{"\033[4 q",1},{"\033[6 q",2}
    };
    unsigned x=PAD+2*cw,y=PAD+2*ch;
    for(unsigned i=0;i<sizeof(shapes)/sizeof(shapes[0]);++i) {
        reset(); feed(shapes[i].mode); feed("\033[?25h"); capture(&window.session,true);
        pixel(x+cw/2,y+ch/2,i==0?255:0,i==0?255:0,i==0?255:0,"focused cursor interior");
        pixel(x,y,i==1?0:255,i==1?0:255,i==1?0:255,"cursor top left");
        pixel(x+cw/2,y+ch-1,i==2?0:255,i==2?0:255,i==2?0:255,"cursor lower edge");
        pixel(x+cw,y+ch/2,0,0,0,"cursor stays in its cell");
        capture(&window.session,false);
        pixel(x+cw/2,y+ch/2,0,0,0,"unfocused cursor is hollow");
        pixel(x,y,255,255,255,"unfocused cursor outline");
        feed("\033[?25l"); capture(&window.session,true);
        pixel(x,y,0,0,0,"hidden cursor has no outline");
    }
    reset(); feed("\033]12;#ff0000\033\\\033[?25h"); capture(&window.session,true);
    pixel(x+cw/2,y+ch/2,255,0,0,"OSC 12 cursor color");
    reset(); feed("\033]12;#000000\033\\M\033[3;3H\033[?25h"); capture(&window.session,true);
    unsigned ink=0;
    for(unsigned yy=y;yy<y+ch;++yy) for(unsigned xx=x;xx<x+cw;++xx)
        if(pixels[((size_t)yy*width+xx)*3]>32) ++ink;
    require(ink>0,"cursor matching the background keeps its text readable");
    puts("PASS cursor block, underline, bar, focus, visibility and OSC 12 color");
}
static void test_text(const char *text,unsigned span,bool tail) {
    reset(); feed(text); feed(tail?"\033[3;4H":"\033[3;3H");
    capture(&window.session,true);
    unsigned char *original=malloc(frame_bytes); require(original!=NULL,"save glyph framebuffer");
    memcpy(original,pixels,frame_bytes);
    feed("\033[?25h"); capture(&window.session,true);
    unsigned x0=PAD+2*cw,y0=PAD+2*ch,ink=0;
    for(unsigned y=0;y<height;++y) for(unsigned x=0;x<width;++x) {
        bool inside=x>=x0 && x<x0+span*cw && y>=y0 && y<y0+ch;
        size_t at=((size_t)y*width+x)*3;
        for(unsigned channel=0;channel<3;++channel) {
            int expected=inside?255-original[at+channel]:original[at+channel];
            require(abs((int)pixels[at+channel]-expected)<=2,
                    "block inverts shaped glyphs only inside the cursor");
        }
        if(inside && original[at]>32) ++ink;
    }
    require(ink>0,"cursor fixture contains visible glyph strokes");
    free(original);
}
static void test_transport(void) {
    const char fixture[]="\xe7\x95\x8c\033[3;4H\033[?25h";
    reset(); feed(fixture);
    capture(&window.session,true);
    /* Each terminal has one presentation consumer, including in the fixture. */
    GhosttyTerminal terminal=NULL;
    require(ghostty_terminal_new(NULL,&terminal,window.session.cols,window.session.rows)==GHOSTTY_SUCCESS &&
            ghostty_terminal_resize(terminal,window.session.cols,window.session.rows,cw,ch)==GHOSTTY_SUCCESS,
            "create snapshot terminal");
    ghostty_terminal_vt_write(terminal,(const uint8_t *)reset_sequence,strlen(reset_sequence));
    ghostty_terminal_vt_write(terminal,(const uint8_t *)fixture,strlen(fixture));
    BtPresenter *presenter=bt_presenter_new(terminal);
    require(presenter!=NULL,"create cursor snapshot presenter");
    BtPresentation *frame=NULL,*decoded=NULL;
    require(!bt_presenter_capture(presenter,1,1,cw,ch,true,&frame),"capture wide cursor snapshot");
    bt_presenter_free(presenter);
    ghostty_terminal_free(terminal);
    uint8_t *wire=NULL; size_t length=0;
    require(!bt_presentation_pack(frame,&wire,&length) &&
            !bt_presentation_unpack(wire,length,&decoded),"round-trip cursor snapshot");
    free(wire); bt_presentation_free(frame);
    require(decoded->cursor.wide_tail,"snapshot preserves wide cursor tail");
    capture(&window.session,true);
    unsigned char *original=malloc(frame_bytes); require(original!=NULL,"save local cursor frame");
    memcpy(original,pixels,frame_bytes);
    BtSession remote={.presentation=decoded}; capture(&remote,true);
    for(size_t i=0,shown=0;i<frame_bytes && shown<8;++i) if(original[i]!=pixels[i]) {
        fprintf(stderr,"transport pixel %zu,%zu channel %zu: local %u remote %u\n",
                i/3%width,i/3/width,i%3,original[i],pixels[i]); ++shown;
    }
    require(!memcmp(original,pixels,frame_bytes),"transported cursor matches local framebuffer");
    decoded->cursor.visual_style=GHOSTTY_RENDER_STATE_CURSOR_VISUAL_STYLE_BLOCK_HOLLOW;
    capture(&remote,true);
    pixel(PAD+2*cw+cw/2,PAD+2*ch+1,0,0,0,"explicit hollow cursor retains its interior");
    pixel(PAD+4*cw-1,PAD+2*ch,255,255,255,"wide hollow cursor covers both cells");
    decoded->cursor.visual_style=GHOSTTY_RENDER_STATE_CURSOR_VISUAL_STYLE_UNDERLINE;
    capture(&remote,true);
    pixel(PAD+4*cw-2,PAD+3*ch-1,255,255,255,"wide underline cursor covers both cells");
    decoded->cursor.visual_style=GHOSTTY_RENDER_STATE_CURSOR_VISUAL_STYLE_BLOCK;
    decoded->cursor.blinking=true;
    /* Sample safely inside each blink phase, leaving time for the capture. */
    for(unsigned phase=0;phase<2;++phase) {
        blink_phase(phase);
        capture(&remote,true);
        pixel(PAD+2*cw+cw/2,PAD+2*ch+1,phase?0:255,phase?0:255,phase?0:255,
              "focused cursor alternates blink phases without new terminal output");
    }
    capture(&remote,false);
    pixel(PAD+2*cw,PAD+2*ch,255,255,255,"unfocused blinking cursor stays visible");
    decoded->cursor.viewport_has_value=false;
    capture(&remote,true);
    pixel(PAD+2*cw,PAD+2*ch,0,0,0,"cursor outside the viewport is omitted");
    capture(&window.session,true); /* Release the borrowed remote session before leaving. */
    free(original); bt_presentation_free(decoded);
    puts("PASS cursor wide head/tail and hollow shape survive presentation transport");
}
static void test_bidi(void) {
    reset();
    feed("\033[H");
    bt_renderer_preedit(window.renderer,"אבג",0,1);
    capture(&window.session,true);
    pixel(PAD+cw/2,PAD,35,43,60,"final RTL composition cluster appears at left");
    pixel(PAD+2*cw+cw/2,PAD,65,85,124,"first logical composition cluster is selected at right");
    pixel(PAD+3*cw-1,PAD,119,192,255,"RTL start caret tracks the right edge");
    bt_renderer_preedit(window.renderer,"אבג",3,0);
    capture(&window.session,true);
    pixel(PAD,PAD,119,192,255,"RTL end caret tracks the left edge");
    bt_renderer_preedit(window.renderer,NULL,0,0);
    reset();
    feed("\033[1;1Hab אבג xy\033[2;6Hא\033[3;5Hב\033[4;4Hג");
    capture(&window.session,true);
    /* Compare each reordered glyph with an isolated instance of the same
     * character: backgrounds alone cannot detect missing/reversed glyphs. */
    for(unsigned i=0;i<3;++i) {
        unsigned col=5-i, ink=0;
        for(unsigned dy=0;dy<ch;++dy) for(unsigned dx=0;dx<cw;++dx) {
            const unsigned char *actual=pixels+((size_t)(PAD+dy)*width+PAD+col*cw+dx)*3;
            const unsigned char *expected=pixels+((size_t)(PAD+(i+1)*ch+dy)*width+PAD+col*cw+dx)*3;
            require(!memcmp(actual,expected,3),"reordered Hebrew glyph matches isolated glyph");
            ink+=actual[0]!=0;
        }
        require(ink>0,"Hebrew glyph has visible ink");
    }
    reset();
    feed("\033[1;1Hאב عربي\033[2;1Hعربي");
    capture(&window.session,true);
    for(unsigned dy=0;dy<ch;++dy) for(unsigned dx=0;dx<4*cw;++dx) {
        const unsigned char *mixed=pixels+((size_t)(PAD+dy)*width+PAD+dx)*3;
        const unsigned char *isolated=pixels+((size_t)(PAD+ch+dy)*width+PAD+dx)*3;
        require(!memcmp(mixed,isolated,3),"Arabic shaping survives adjacent Hebrew in the same font");
    }
    /* Hebrew cells retain their original attributes and capture coordinates. */
    reset();
    feed("\033[1;1Hab \033[48;2;204;0;0mא\033[48;2;0;204;0mב\033[48;2;0;0;204mג\033[0m xy 12");
    capture(&window.session,true);
    pixel(PAD+3*cw,PAD,0,0,204,"RTL final logical cell background moves left");
    pixel(PAD+4*cw,PAD,0,204,0,"RTL middle cell background stays centered");
    pixel(PAD+5*cw,PAD,204,0,0,"RTL first logical cell background moves right");
    unsigned logical=99;
    require(!bt_bidi_selection_column(window.session.terminal,window.session.cols,0,3,&logical)
            && logical==5,"selection visual-to-logical mapping");
    require(!bt_bidi_selection_column(window.session.terminal,window.session.cols,0,5,&logical)
            && logical==3,"selection reverse endpoint mapping");
    feed("\033[1;4H\033[6 q\033[?25h");
    capture(&window.session,true);
    pixel(PAD+5*cw,PAD,255,255,255,"cursor follows its logical Hebrew cell");
    feed("\033[?25l");
    BtSelectionDrag drag={0};
    require(bt_selection_drag_event(&drag,window.session.terminal,window.session.cols,window.session.rows,
            cw,ch,PAD,PAD+3*cw,PAD,true,false,bt_millis())>0,"select visual Hebrew cell");
    capture(&window.session,true);
    pixel(PAD+3*cw,PAD,59,85,119,"selection highlight follows reordered cell");
    size_t selected_length=0;
    char *selected_text=bt_session_text(&window.session,BT_TEXT_SELECTION,&selected_length);
    require(selected_text && !strcmp(selected_text,"ג"),"copy returns the visually selected logical character");
    free(selected_text);
    bt_selection_drag_reset(&drag);
    reset();
    const char *fixture="\033[1;1Habc שלום 123 (عربي) 界 é";
    feed(fixture);
    capture(&window.session,true);
    unsigned char *original=malloc(frame_bytes);
    require(original!=NULL,"allocate bidi reference"); memcpy(original,pixels,frame_bytes);
    GhosttyTerminal terminal=NULL;
    require(ghostty_terminal_new(NULL,&terminal,window.session.cols,window.session.rows)==GHOSTTY_SUCCESS &&
            ghostty_terminal_resize(terminal,window.session.cols,window.session.rows,cw,ch)==GHOSTTY_SUCCESS,
            "create bidi snapshot terminal");
    ghostty_terminal_vt_write(terminal,(const uint8_t *)reset_sequence,strlen(reset_sequence));
    ghostty_terminal_vt_write(terminal,(const uint8_t *)fixture,strlen(fixture));
    BtPresenter *presenter=bt_presenter_new(terminal);
    BtPresentation *frame=NULL,*decoded=NULL;
    require(presenter && !bt_presenter_capture(presenter,1,1,cw,ch,true,&frame),"capture bidi logical frame");
    bt_presenter_free(presenter); ghostty_terminal_free(terminal);
    uint8_t *wire=NULL; size_t length=0;
    require(frame->bidi_visual && frame->bidi_levels && frame->row_flags,"authoritative layout arrays captured");
    uint16_t saved_map=frame->bidi_visual[0]; frame->bidi_visual[0]=frame->bidi_visual[1];
    require(bt_presentation_pack(frame,&wire,&length)<0 && !wire,"codec rejects non-bijective visual maps");
    frame->bidi_visual[0]=saved_map;
    unsigned char saved_level=frame->bidi_levels[0]; frame->bidi_levels[0]=255;
    require(bt_presentation_pack(frame,&wire,&length)<0 && !wire,"codec rejects invalid embedding levels");
    frame->bidi_levels[0]=saved_level;
    require(!bt_presentation_pack(frame,&wire,&length) &&
            !bt_presentation_unpack(wire,length,&decoded),"bidi presentation transport");
    require(wire[8]==3 && decoded->bidi_visual && !memcmp(frame->bidi_visual,decoded->bidi_visual,
            frame->cell_count*sizeof(*frame->bidi_visual)),"version three preserves the authoritative visual map");
    require(decoded->codepoint_count==frame->codepoint_count &&
            !memcmp(decoded->codepoints,frame->codepoints,frame->codepoint_count*sizeof(uint32_t)),
            "transport preserves logical codepoints");
    BtSession remote={.presentation=decoded};
    capture(&remote,true);
    require(!memcmp(original,pixels,frame_bytes),"remote mixed-direction framebuffer equals local");
    capture(&window.session,true);
    free(original); free(wire); bt_presentation_free(frame); bt_presentation_free(decoded);
    puts("PASS bidi mixed Hebrew/Arabic/numbers, cell attributes, cursor, selection and transport");
}
static void test_paragraph_preedit(void) {
    reset();
    /* A strong RTL prefix at the end of row zero controls neutral characters
     * at the beginning of row one. A hard newline must give a different map. */
    feed("\033[1;1Haaaaaaaaaaaaaaaaaaaaאבגד..הx");
    capture(&window.session,true);
    require(bt_renderer_visual_column(window.renderer,0,1)==2 &&
            bt_renderer_visual_column(window.renderer,2,1)==0,"framebuffer uses whole-paragraph neutral resolution");
    reset(); feed("\033[1;1Haaaaaaaaaaaaaaaaaaaaאבגד\r\n..הx");
    capture(&window.session,true);
    require(bt_renderer_visual_column(window.renderer,0,1)==0 &&
            bt_renderer_visual_column(window.renderer,2,1)==2,"hard newline separates framebuffer paragraphs");
    reset(); feed("\033[1;1H");
    bt_renderer_preedit(window.renderer,"אב عربي",0,0);
    capture(&window.session,true);
    unsigned char *mixed=malloc(frame_bytes); require(mixed!=NULL,"save IME mixed frame");
    memcpy(mixed,pixels,frame_bytes);
    bt_renderer_preedit(window.renderer,"عربي",0,0);
    capture(&window.session,true);
    require(bt_renderer_ime_column(window.renderer,0,0)==4,"RTL composition starts at the right-hand caret boundary");
    unsigned ink=0;
    /* Ignore caret columns and underline; compare Arabic contextual glyphs in
     * the shared visual left part of each composition. */
    for(unsigned dy=1;dy+3<ch;++dy) for(unsigned dx=2;dx+2<3*cw;++dx) {
        size_t at=((size_t)(PAD+dy)*width+PAD+dx)*3;
        require(!memcmp(mixed+at,pixels+at,3),"IME Arabic context survives adjacent Hebrew");
        ink+=pixels[at]>200;
    }
    require(ink>0,"IME Arabic has visible glyphs");
    free(mixed);
    bt_renderer_preedit(window.renderer,"عربي",4,0);
    capture(&window.session,true);
    require(bt_renderer_ime_column(window.renderer,0,0)==0,"RTL composition ends at the left-hand caret boundary");
    bt_renderer_preedit(window.renderer,"אבגדאבגדאבגדאבגדאבגדאבגדאבגדאבגד",28,2);
    capture(&window.session,true); /* Visual scrolling and active range stay bounded. */
    bt_renderer_preedit(window.renderer,NULL,0,0);
    puts("PASS paragraph framebuffer and full-composition bidi IME shaping");
}
int main(void) {
    char helper[PATH_MAX]; require(realpath("build/batty-session",helper)!=NULL,"session helper");
    char *args[]={"/bin/cat",NULL};
    require(!bt_window_open(&window,helper,args,environ,24,8,"monospace",16,false),"open cursor test window");
    cw=window.session.cell_width; ch=window.session.cell_height;
    require(cw>=4 && ch>=8,"cursor font metrics");
    test_shapes();
    test_decorations();
    test_text("M next",1,false);
    test_text("ffi ->",1,false);
    test_text("e\xcc\x81",1,false);
    test_text("\033[1;3;4;9mM next\033[0m",1,false);
    test_text("\xe7\x95\x8c next",2,false);
    test_text("\xe7\x95\x8c next",2,true);
    puts("PASS cursor readable glyphs, shaping, combining marks, decorations and wide characters");
    test_transport();
    test_bidi();
    test_paragraph_preedit();
    free(pixels); pixels=NULL; bt_window_close(&window); return 0;
}
