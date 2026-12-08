#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run inside a PTY with the bundled Kilix pane SDK."""
import json
from pathlib import Path
import sys
import time
import traceback

from kilix_sdk import geometry, panes

report = Path(sys.argv[1])
try:
    me = panes.snapshot().me()
    assert me is not None
    raw, placement = geometry.current(timeout=2)
    assert placement.pane_id == me.id and placement.grid == (me.columns, me.lines)
    assert raw['screen_coordinates_supported'] and placement.visible
    screen = placement.screen_rect((0, 0, 80, 40), (80, 40), placement.grid)
    assert screen[2] > 0 and screen[3] > 0
    x, y = placement.canvas_point(screen[0], screen[1], (80, 40), placement.grid)
    assert abs(x) < 1 and abs(y) < 1
    left = panes.split('left', command=('/bin/cat',), title='SDK left', take_focus=False)
    snapshot = panes.snapshot()
    assert snapshot.find_pane(left).tab_id == me.tab_id
    panes.focus(left)
    before = panes.snapshot().find_pane(left)
    receipt = panes.resize(left, delta_columns=2)
    assert receipt['schema'] == 'kilix.pane.resize/v1' and receipt['completion_verified']
    assert receipt['pane_id'] == left and receipt['observed'] == before.columns + 2
    assert receipt['identities_preserved'] and receipt['other_tab_titles_preserved']
    after = panes.snapshot().find_pane(left)
    assert after.columns == before.columns + 2 and after.lines == before.lines
    raw = json.loads(panes._check(['get-pane-geometry', '--match', f'id:{left}'], 'pane geometry'))
    assert geometry.PaneGeometry.parse(raw, left).grid == (after.columns, after.lines)
    panes.send(left, 'SDK café 世界', submit=True)
    deadline = time.monotonic() + 5
    while 'SDK café 世界' not in panes.read(left):
        assert time.monotonic() < deadline
        time.sleep(.02)
    assert '\x1b[' in panes.read_raw(left, ansi=True, cursor=True)
    new = panes.new_tab(title='SDK new page', command=('/bin/cat',))
    tab = panes.snapshot().find_pane(new).tab_id
    panes.rename_tab('tab:' + str(tab), 'SDK renamed')
    assert panes.snapshot().tab_index()[tab].title == 'SDK renamed'
    index = panes.move_tab(-1)
    assert index > 0 and panes.move_tab(1) != index
    panes.fullscreen()
    panes.fullscreen()
    panes.close('tab:' + str(tab))
    panes.close(left)
    assert panes.snapshot().me().id == me.id
    result = {'passed': True, 'self': me.id}
except Exception:
    result = {'passed': False, 'error': traceback.format_exc()}
report.write_text(json.dumps(result))
input()
