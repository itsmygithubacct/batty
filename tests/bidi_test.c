/* SPDX-License-Identifier: MIT */
#define _POSIX_C_SOURCE 200809L
#include "bidi.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static void check(bool ok,const char *message) {
    if(!ok) { fprintf(stderr,"FAIL bidi: %s\n",message); exit(1); }
}
static void fixture(const uint32_t *points,unsigned n,const unsigned *expected) {
    BtPresentationCell cells[64]={0}; unsigned map[64]; unsigned char levels[64];
    check(n<=64,"fixture size");
    for(unsigned i=0;i<n;++i) { cells[i].offset=i; cells[i].length=1; }
    check(!bt_bidi_row(cells,points,n,map,levels),"resolve row");
    for(unsigned i=0;i<n;++i) {
        if(map[i]!=expected[i]) fprintf(stderr,"cell %u expected %u got %u\n",i,expected[i],map[i]);
        check(map[i]==expected[i],"expected UAX9 visual order");
    }
}
static void conformance(const char *path) {
    FILE *file=fopen(path,"r"); check(file!=NULL,"open Unicode fixtures");
    char *line=NULL; size_t capacity=0; unsigned cases=0;
    while(getline(&line,&capacity,file)>0) {
        if(line[0]=='#' || line[0]=='\n') continue;
        char *fields[5],*save=NULL; unsigned nf=0;
        for(char *p=strtok_r(line,";",&save);p && nf<5;p=strtok_r(NULL,";",&save)) fields[nf++]=p;
        check(nf==5,"Unicode fixture fields");
        uint32_t points[2048]; BtPresentationCell cells[2048]={0};
        unsigned map[2048],order[2048]; unsigned char levels[2048]; int expected[2048];
        unsigned n=0;
        for(char *p=strtok_r(fields[0]," ",&save);p;p=strtok_r(NULL," ",&save)) {
            check(n<2048,"Unicode fixture bound"); points[n]=(uint32_t)strtoul(p,NULL,16);
            cells[n].offset=n; cells[n].length=1; ++n;
        }
        unsigned policy=(unsigned)strtoul(fields[1],NULL,10);
        check(!bt_bidi_paragraph(cells,points,n,1,policy,map,levels),"Unicode paragraph resolution");
        unsigned i=0;
        for(char *p=strtok_r(fields[3]," ",&save);p;p=strtok_r(NULL," ",&save)) expected[i++]=*p=='x'?-1:atoi(p);
        check(i==n,"Unicode expected levels length");
        for(i=0;i<n;++i) {
            if(expected[i]>=0 && levels[i]!=expected[i]) fprintf(stderr,"Unicode case %u cell %u: level %u expected %d\n",cases,i,levels[i],expected[i]);
            check(expected[i]<0 || levels[i]==expected[i],"Unicode embedding levels"); order[map[i]]=i;
        }
        i=0;
        for(char *p=strtok_r(fields[4]," \r\n",&save);p;p=strtok_r(NULL," \r\n",&save)) {
            while(i<n && expected[order[i]]<0) ++i;
            check(i<n && order[i]==strtoul(p,NULL,10),"Unicode visual order excluding X9 controls"); ++i;
        }
        ++cases;
    }
    free(line); fclose(file); check(cases>=290,"Unicode fixture count");
    printf("PASS %u Unicode 16 conformance fixtures\n",cases);
}
static void paragraphs(void) {
    uint32_t points[]={0x5d0,0x5d1,0x5d2,0x5d3,'.','.',0x5d4,'x'};
    BtPresentationCell cells[8]={0}; unsigned map[8]; unsigned char levels[8];
    for(unsigned i=0;i<8;++i) { cells[i].offset=i; cells[i].length=1; }
    check(!bt_bidi_paragraph(cells,points,4,2,BT_BIDI_LTR,map,levels),"soft-wrapped paragraph");
    check(map[4]==2 && map[5]==1 && map[6]==0 && map[7]==3,"neutral resolution crosses the soft wrap");
    check(!bt_bidi_paragraph(cells+4,points,4,1,BT_BIDI_LTR,map,levels),"hard-break paragraph");
    check(map[0]==0 && map[1]==1 && map[2]==2,"hard break resets neutral context");
    check(!bt_bidi_paragraph(cells,points,4,2,BT_BIDI_FORCE_LTR,map,levels),"force_ltr policy");
    for(unsigned i=0;i<8;++i) check(map[i]==i%4 && !levels[i],"force_ltr bypasses reorder and RTL shaping");
    puts("PASS soft/hard boundaries and force_ltr");
}
int main(int argc, char **argv) {
    paragraphs(); conformance(argc>1?argv[1]:"tests/data/bidi-character-16.txt");
    const uint32_t latin[]={'a','b',' ','1','2'};
    const unsigned identity[]={0,1,2,3,4}; fixture(latin,5,identity);
    const uint32_t mixed[]={'a',' ',0x5d0,0x5d1,0x5d2,' ','x'};
    const unsigned reversed[]={0,1,4,3,2,5,6}; fixture(mixed,7,reversed);
    /* Weak numbers retain LTR order inside the RTL sequence. */
    const uint32_t numbers[]={'a',' ',0x5d0,0x5d1,' ','1','2',' ','x'};
    const unsigned numeric[]={0,1,6,5,4,2,3,7,8}; fixture(numbers,9,numeric);
    const uint32_t brackets[]={'a',' ', '(',0x5d0,0x5d1,')',' ','x'};
    const unsigned paired[]={0,1,2,4,3,5,6,7}; fixture(brackets,8,paired);
    const uint32_t arabic[]={0x633,0x644,0x627,0x645,' ','a'};
    const unsigned arabic_map[]={3,2,1,0,4,5}; fixture(arabic,6,arabic_map);
    BtPresentationCell cells[6]={0};
    const uint32_t points[]={0x5d0,0x5b0,0x1f600,0x5d1,' ','x'};
    cells[0]=(BtPresentationCell){.offset=0,.length=2};
    cells[1]=(BtPresentationCell){.offset=2,.length=1,.wide=GHOSTTY_CELL_WIDE_WIDE};
    cells[2].wide=GHOSTTY_CELL_WIDE_SPACER_TAIL;
    cells[3]=(BtPresentationCell){.offset=3,.length=1};
    cells[4]=(BtPresentationCell){.offset=4,.length=1};
    cells[5]=(BtPresentationCell){.offset=5,.length=1};
    unsigned map[6]; unsigned char levels[6];
    check(!bt_bidi_row(cells,points,6,map,levels),"wide/combining row");
    bool seen[6]={0};
    for(unsigned x=0;x<6;++x) { check(map[x]<6 && !seen[map[x]],"cell map is bijective"); seen[map[x]]=true; }
    check(map[2]==map[1]+1 && levels[2]==levels[1],"wide head/tail remain adjacent and ordered");
    check(map[0]==3 && map[3]==0 && (levels[1]&1),"neutral wide grapheme participates in RTL reversal");
    check(levels[0]&1,"Hebrew combining grapheme resolves RTL");
    puts("PASS bidi LTR, Hebrew, Arabic, numbers, paired brackets and atomic wide/combining cells");
    return 0;
}
