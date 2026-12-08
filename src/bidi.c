/* SPDX-License-Identifier: MIT */
#include "bidi.h"
#include <fribidi.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>

static int failed(int code) { errno=code; return -1; }

unsigned bt_bidi_policy(void) {
    const char *value=getenv("BATTY_BIDI");
    if(value && !strcmp(value,"rtl")) return BT_BIDI_RTL;
    if(value && !strcmp(value,"auto")) return BT_BIDI_AUTO;
    if(value && !strcmp(value,"force_ltr")) return BT_BIDI_FORCE_LTR;
    return BT_BIDI_LTR;
}

/* UAX #9 resolves levels for the entire paragraph, then applies L1/L2 to each
 * physical line. Reordering must never move a cell to another terminal row. */
int bt_bidi_paragraph(const BtPresentationCell *cells, const uint32_t *points,
                     unsigned cols, unsigned rows, unsigned policy,
                     unsigned *visual, unsigned char *levels) {
    size_t cell_count=(size_t)cols*rows, count=0;
    bool ascii=true;
    if(!cols || !rows || policy>BT_BIDI_FORCE_LTR) return failed(EINVAL);
    if(cell_count>BT_BIDI_MAX_CELLS) return failed(E2BIG);
    for(size_t x=0;x<cell_count;++x) {
        visual[x]=(unsigned)(x%cols); levels[x]=0;
        for(unsigned j=0;j<cells[x].length;++j)
            if(points[cells[x].offset+j]>=128) ascii=false;
        if(cells[x].wide!=GHOSTTY_CELL_WIDE_SPACER_TAIL)
            count+=cells[x].length?cells[x].length:1;
    }
    if(policy==BT_BIDI_FORCE_LTR || (ascii && policy==BT_BIDI_LTR)) return 0;
    if(count>BT_PRESENTATION_MAX_CODEPOINTS) return failed(E2BIG);
    FriBidiChar *text=malloc(count*sizeof(*text));
    FriBidiCharType *types=malloc(count*sizeof(*types));
    FriBidiBracketType *brackets=malloc(count*sizeof(*brackets));
    FriBidiLevel *embedding=malloc(count*sizeof(*embedding));
    FriBidiStrIndex *order=malloc(count*sizeof(*order));
    unsigned *owner=malloc(count*sizeof(*owner));
    size_t *line=calloc(rows+1,sizeof(*line));
    bool *seen=calloc(cell_count,sizeof(*seen));
    int result=-1; errno=ENOMEM;
    if(!text || !types || !brackets || !embedding || !order || !owner || !seen || !line) goto done;
    size_t n=0;
    for(size_t x=0;x<cell_count;++x) {
        if(x%cols==0) line[x/cols]=n;
        if(cells[x].wide==GHOSTTY_CELL_WIDE_SPACER_TAIL) continue;
        unsigned length=cells[x].length?cells[x].length:1;
        for(unsigned j=0;j<length;++j) {
            text[n]=cells[x].length?points[cells[x].offset+j]:' ';
            owner[n]=(unsigned)x; order[n]=(FriBidiStrIndex)n; ++n;
        }
    }
    line[rows]=n;
    fribidi_get_bidi_types(text,(FriBidiStrIndex)n,types);
    fribidi_get_bracket_types(text,(FriBidiStrIndex)n,types,brackets);
    FriBidiParType base=policy==BT_BIDI_RTL?FRIBIDI_PAR_RTL:
        policy==BT_BIDI_AUTO?FRIBIDI_PAR_ON:FRIBIDI_PAR_LTR;
    if(!fribidi_get_par_embedding_levels_ex(types,brackets,(FriBidiStrIndex)n,&base,embedding)) goto done;
    for(unsigned y=0;y<rows;++y) {
        size_t start=line[y], end=line[y+1];
        if(end>start && !fribidi_reorder_line(0,types,(FriBidiStrIndex)(end-start),
                (FriBidiStrIndex)start,base,embedding,NULL,order)) goto done;
        for(size_t i=start;i<end;++i)
            if(i==start || owner[i]!=owner[i-1]) levels[owner[i]]=embedding[i];
        unsigned dst=0;
        for(size_t i=start;i<end;++i) {
            unsigned x=owner[order[i]];
            if(seen[x]) continue;
            seen[x]=true; visual[x]=dst++;
            if(cells[x].wide==GHOSTTY_CELL_WIDE_WIDE && x%cols+1<cols &&
               cells[x+1].wide==GHOSTTY_CELL_WIDE_SPACER_TAIL) {
                seen[x+1]=true; visual[x+1]=dst++; levels[x+1]=levels[x];
            }
        }
        for(size_t x=(size_t)y*cols;x<(size_t)(y+1)*cols;++x)
            if(!seen[x]) visual[x]=dst++;
    }
    result=0;
done:
    free(text); free(types); free(brackets); free(embedding); free(order);
    free(owner); free(seen); free(line);
    return result;
}
int bt_bidi_row(const BtPresentationCell *cells, const uint32_t *points, unsigned cols,
                unsigned *visual, unsigned char *levels) {
    return bt_bidi_paragraph(cells,points,cols,1,BT_BIDI_LTR,visual,levels);
}
static int row_flags(GhosttyTerminal terminal, unsigned row, unsigned char *flags) {
    GhosttyGridRef ref=GHOSTTY_INIT_SIZED(GhosttyGridRef);
    GhosttyPoint point={.tag=GHOSTTY_POINT_TAG_SCREEN,.value.coordinate={0,row}};
    GhosttyRow raw; bool wrap=false,continuation=false;
    if(ghostty_terminal_grid_ref(terminal,point,&ref)!=GHOSTTY_SUCCESS ||
       ghostty_grid_ref_row(&ref,&raw)!=GHOSTTY_SUCCESS ||
       ghostty_row_get(raw,GHOSTTY_ROW_DATA_WRAP,&wrap)!=GHOSTTY_SUCCESS ||
       ghostty_row_get(raw,GHOSTTY_ROW_DATA_WRAP_CONTINUATION,&continuation)!=GHOSTTY_SUCCESS) return failed(EIO);
    *flags=(wrap?1:0)|(continuation?2:0); return 0;
}
/* A retained ASCII paragraph can be much larger than the visible frame.
 * Check it through the streaming formatter without allocating per-cell state.
 * Stop on the first non-ASCII byte, then use the general resolver. */
static bool ascii_writer(void *userdata, const uint8_t *data, size_t length) {
    bool *ascii=userdata;
    for(size_t i=0;i<length;++i) if(data[i]>=128) { *ascii=false; return false; }
    return true;
}
static int paragraph_ascii(GhosttyTerminal terminal, unsigned cols, unsigned first, unsigned last) {
    GhosttySelection selection=GHOSTTY_INIT_SIZED(GhosttySelection);
    GhosttyPoint start={.tag=GHOSTTY_POINT_TAG_SCREEN,.value.coordinate={0,first}};
    GhosttyPoint end={.tag=GHOSTTY_POINT_TAG_SCREEN,.value.coordinate={(uint16_t)(cols-1),last}};
    if(ghostty_terminal_grid_ref(terminal,start,&selection.start)!=GHOSTTY_SUCCESS ||
       ghostty_terminal_grid_ref(terminal,end,&selection.end)!=GHOSTTY_SUCCESS) return failed(EIO);
    GhosttyFormatterTerminalOptions options=GHOSTTY_INIT_SIZED(GhosttyFormatterTerminalOptions);
    options.emit=GHOSTTY_FORMATTER_FORMAT_PLAIN; options.unwrap=true; options.selection=&selection;
    GhosttyFormatter formatter=NULL;
    if(ghostty_formatter_terminal_new(NULL,&formatter,terminal,options)!=GHOSTTY_SUCCESS) return failed(ENOMEM);
    bool ascii=true;
    GhosttyWriter writer={.userdata=&ascii,.write=ascii_writer};
    GhosttyResult result=ghostty_formatter_format(formatter,writer);
    ghostty_formatter_free(formatter);
    if(!ascii) return 0;
    return result==GHOSTTY_SUCCESS?1:failed(EIO);
}
/* Read all of the paragraph, including text above/below the viewport. Bounds
 * fail explicitly rather than silently resetting the paragraph base at an edge. */
static int terminal_paragraph(GhosttyTerminal terminal, unsigned cols, unsigned target, unsigned wanted_rows,
                              unsigned *first, unsigned *last, unsigned **map,
                              unsigned char **levels) {
    size_t total=0; unsigned char flags;
    if(ghostty_terminal_get(terminal,GHOSTTY_TERMINAL_DATA_TOTAL_ROWS,&total)!=GHOSTTY_SUCCESS ||
       target>=total || !cols || cols>1000) return failed(EINVAL);
    *first=*last=target;
    while(*first) {
        if(row_flags(terminal,*first-1,&flags)) return -1;
        if(!(flags&1)) break;
        --*first;
    }
    while(*last+1<total) {
        if(row_flags(terminal,*last,&flags)) return -1;
        if(!(flags&1)) break;
        ++*last;
    }
    unsigned policy=bt_bidi_policy();
    int ascii=policy==BT_BIDI_FORCE_LTR?1:
        (policy==BT_BIDI_LTR || policy==BT_BIDI_AUTO)?paragraph_ascii(terminal,cols,*first,*last):0;
    if(ascii<0) return -1;
    if(ascii) {
        /* Only the requested visible rows need an identity map. */
        *first=target; *last=target+wanted_rows-1;
        size_t count=(size_t)cols*wanted_rows;
        *map=malloc(count*sizeof(**map)); *levels=calloc(count,1);
        if(!*map || !*levels) { free(*map); free(*levels); *map=NULL; *levels=NULL; return failed(ENOMEM); }
        for(size_t x=0;x<count;++x) (*map)[x]=(unsigned)(x%cols);
        return 0;
    }
    size_t count=(size_t)(*last-*first+1)*cols;
    if(count>BT_BIDI_MAX_CELLS) return failed(E2BIG);
    BtPresentationCell *cells=calloc(count,sizeof(*cells));
    *map=malloc(count*sizeof(**map)); *levels=malloc(count);
    uint32_t *points=NULL; size_t used=0,capacity=0;
    int result=-1; errno=ENOMEM;
    if(!cells || !*map || !*levels) goto done;
    for(size_t x=0;x<count;++x) {
        GhosttyGridRef ref=GHOSTTY_INIT_SIZED(GhosttyGridRef);
        GhosttyPoint point={.tag=GHOSTTY_POINT_TAG_SCREEN,
            .value.coordinate={(uint16_t)(x%cols),*first+(unsigned)(x/cols)}};
        GhosttyCell cell; size_t length=0;
        if(ghostty_terminal_grid_ref(terminal,point,&ref)!=GHOSTTY_SUCCESS ||
           ghostty_grid_ref_cell(&ref,&cell)!=GHOSTTY_SUCCESS ||
           ghostty_cell_get(cell,GHOSTTY_CELL_DATA_WIDE,&cells[x].wide)!=GHOSTTY_SUCCESS) goto done;
        GhosttyResult rc=ghostty_grid_ref_graphemes(&ref,NULL,0,&length);
        if(rc!=GHOSTTY_SUCCESS && rc!=GHOSTTY_OUT_OF_SPACE) goto done;
        if(length>BT_PRESENTATION_MAX_CODEPOINTS-used) { errno=E2BIG; goto done; }
        if(used+length>capacity) {
            capacity=used+length+4096;
            uint32_t *next=realloc(points,capacity*sizeof(*points));
            if(!next) goto done;
            points=next;
        }
        if(length && ghostty_grid_ref_graphemes(&ref,points+used,length,&length)!=GHOSTTY_SUCCESS) goto done;
        cells[x].offset=(uint32_t)used; cells[x].length=(uint32_t)length; used+=length;
    }
    result=bt_bidi_paragraph(cells,points,cols,*last-*first+1,bt_bidi_policy(),*map,*levels);
done:
    free(cells); free(points);
    if(result) { free(*map); free(*levels); *map=NULL; *levels=NULL; }
    return result;
}
static int screen_row(GhosttyTerminal terminal, unsigned row, unsigned *screen) {
    GhosttyGridRef ref=GHOSTTY_INIT_SIZED(GhosttyGridRef);
    GhosttyPoint point={.tag=GHOSTTY_POINT_TAG_VIEWPORT,.value.coordinate={0,row}};
    GhosttyPointCoordinate coordinate;
    if(ghostty_terminal_grid_ref(terminal,point,&ref)!=GHOSTTY_SUCCESS ||
       ghostty_terminal_point_from_grid_ref(terminal,&ref,GHOSTTY_POINT_TAG_SCREEN,&coordinate)!=GHOSTTY_SUCCESS) return failed(EIO);
    *screen=coordinate.y; return 0;
}
static int capture_layout(GhosttyTerminal terminal, BtPresentation *f, const BtPresentation *cached) {
    unsigned screen;
    if(screen_row(terminal,0,&screen)) return -1;
    f->bidi_visual=malloc(f->cell_count*sizeof(*f->bidi_visual));
    f->bidi_levels=malloc(f->cell_count); f->row_flags=malloc(f->rows);
    f->bidi_policy=bt_bidi_policy();
    if(!f->bidi_visual || !f->bidi_levels || !f->row_flags) return failed(ENOMEM);
    for(unsigned y=0;y<f->rows;++y)
        if(row_flags(terminal,screen+y,&f->row_flags[y])) return -1;
    unsigned *visible_map=malloc(f->cell_count*sizeof(*visible_map));
    if(!visible_map) return failed(ENOMEM);
    int result=-1;
    for(unsigned y=0;y<f->rows;) {
        unsigned end=y+1;
        while(end<f->rows && (f->row_flags[end-1]&1)) ++end;
        size_t dst=(size_t)y*f->cols, count=(size_t)(end-y)*f->cols;
        bool outside=(y==0 && (f->row_flags[0]&2)) ||
                     (end==f->rows && (f->row_flags[end-1]&1));
        if(!outside && cached) {
            /* Only used after VT reports no visible damage. Interior paragraphs
             * cannot change through an offscreen edit; compare row flags too. */
            memcpy(f->bidi_visual+dst,cached->bidi_visual+dst,count*sizeof(*f->bidi_visual));
            memcpy(f->bidi_levels+dst,cached->bidi_levels+dst,count);
        } else if(!outside && f->cells) {
            /* The presentation already owns these graphemes. Avoid thousands
             * of redundant grid lookups on every normal ASCII redraw. */
            if(bt_bidi_paragraph(f->cells+dst,f->codepoints,f->cols,end-y,f->bidi_policy,
                                 visible_map+dst,f->bidi_levels+dst)) goto done;
            for(size_t x=0;x<count;++x) f->bidi_visual[dst+x]=(uint16_t)visible_map[dst+x];
        } else {
            unsigned first,last,*map=NULL; unsigned char *levels=NULL;
            if(terminal_paragraph(terminal,f->cols,screen+y,end-y,&first,&last,&map,&levels)) goto done;
            size_t src=(size_t)(screen+y-first)*f->cols;
            for(size_t x=0;x<count;++x) f->bidi_visual[dst+x]=(uint16_t)map[src+x];
            memcpy(f->bidi_levels+dst,levels+src,count);
            free(map); free(levels);
        }
        y=end;
    }
    result=0;
done:
    free(visible_map); return result;
}
int bt_bidi_capture(GhosttyTerminal terminal, BtPresentation *f) {
    return capture_layout(terminal,f,NULL);
}
int bt_bidi_refresh_context(GhosttyTerminal terminal, BtPresentation *f, const BtPresentation *cached) {
    return capture_layout(terminal,f,cached);
}
int bt_bidi_selection_column(GhosttyTerminal terminal, unsigned cols, unsigned row,
                              unsigned visual, unsigned *logical) {
    unsigned screen,first,last,*map=NULL; unsigned char *levels=NULL;
    if(screen_row(terminal,row,&screen) || terminal_paragraph(terminal,cols,screen,1,&first,&last,&map,&levels)) return -1;
    int result=-1; errno=ENOMEM;
    for(unsigned x=0;x<cols;++x) if(map[(size_t)(screen-first)*cols+x]==visual) {
        *logical=x; result=0; break;
    }
    free(map); free(levels); return result;
}
