/* SPDX-License-Identifier: MIT */
#ifndef BATTY_SEARCH_H
#define BATTY_SEARCH_H
#include "session.h"
#include <SDL.h>
typedef struct { size_t start, length; } BtSearchMatch;
typedef struct {
    bool active, dirty, edited, regex, insensitive, refresh, live, composing;
    bool pager_requested, pager, pager_failed;
    uint64_t next_refresh;
    char pager_file[4096];
    uint64_t ticket, seed_ticket;
    char query[257], status[96];
    char *text;
    BtSearchMatch *matches;
    size_t count, current, top;
    BtSession view;
} BtSearch;
bool bt_search_trigger(const SDL_Event *);
int bt_search_open(BtSearch *, BtSession *, bool selection);
int bt_search_open_mode(BtSearch *, BtSession *, bool selection, bool pager, unsigned flags);
void bt_search_close(BtSearch *, BtSession *);
void bt_search_event(BtSearch *, const SDL_Event *);
void bt_search_poll(BtSearch *, BtSession *);
BtSession *bt_search_view(BtSearch *, BtSession *);
#endif
