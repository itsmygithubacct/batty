/* SPDX-License-Identifier: MIT */
#ifndef BATTY_SHELL_REGIONS_H
#define BATTY_SHELL_REGIONS_H
#include <ghostty/vt.h>
typedef struct BtShellRegions BtShellRegions;
BtShellRegions *bt_shell_regions_new(GhosttyTerminal);
void bt_shell_regions_free(BtShellRegions *);
void bt_shell_regions_osc(void *, const char *, size_t);
/* 0 last, 1 first visible, 2 last visited, 3 last nonempty. */
char *bt_shell_regions_text(BtShellRegions *, unsigned kind, bool ansi, bool unwrap, size_t *);
int bt_shell_regions_visit(BtShellRegions *, int delta);
char *bt_shell_regions_metadata(BtShellRegions *, bool attention, size_t *);
#endif
