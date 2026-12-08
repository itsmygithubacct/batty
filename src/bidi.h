/* SPDX-License-Identifier: MIT */
#ifndef BATTY_BIDI_H
#define BATTY_BIDI_H
#include "presentation.h"
#define BT_BIDI_MAX_CELLS 1000000u
enum { BT_BIDI_LTR, BT_BIDI_RTL, BT_BIDI_AUTO, BT_BIDI_FORCE_LTR };
unsigned bt_bidi_policy(void);
int bt_bidi_capture(GhosttyTerminal, BtPresentation *);
/* Refresh offscreen context only after the presenter reports no visible damage. */
int bt_bidi_refresh_context(GhosttyTerminal, BtPresentation *, const BtPresentation *cached);
int bt_bidi_paragraph(const BtPresentationCell *, const uint32_t *, unsigned cols,
                     unsigned rows, unsigned policy, unsigned *visual, unsigned char *levels);
/* Resolve a physical terminal row with an LTR paragraph base. Output maps
 * logical cell columns to visual columns; wide cells and graphemes are atomic.
 * State, captures and application mouse coordinates remain logical/unchanged. */
int bt_bidi_row(const BtPresentationCell *, const uint32_t *, unsigned cols,
                unsigned *visual, unsigned char *levels);
/* Selection hit testing reads current state, including after autoscroll, without
 * consuming the terminal's render damage or retaining invalid grid references. */
int bt_bidi_selection_column(GhosttyTerminal, unsigned cols, unsigned row,
                              unsigned visual, unsigned *logical);
#endif
