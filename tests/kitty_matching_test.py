#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kitty match expressions over multiple panes, tabs and OS windows."""
from argparse import Namespace
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
from kitty_compat import Workspace

w = Workspace.__new__(Workspace)
w.path = 'one'
w.own = 10
w.panes = [dict(id=identity, tab=tab, window=window, page_index=index,
                title=title, page_title=page_title, active=active,
                tab_active=tab_active, os_window_focused=window == 1,
                pid=identity + 100, _foreground=[], _endpoint='one' if window == 1 else 'two',
                _process=dict(cwd='/tmp/a b', cmdline=['python3', 'hello world'],
                              env=env))
           for identity, tab, window, index, title, page_title, active, tab_active, env in [
               (10, 20, 1, 1, 'alpha', 'first', True, True, {'TEST_A': 'yes'}),
               (12, 20, 1, 1, 'beta', 'first', False, False, {'TEST_B': 'yes'}),
               (15, 30, 1, 3, 'gamma', 'second', False, True, {}),
               (40, 50, 2, 1, 'delta', 'third', True, True, {})]]

for p in w.panes:
    p['pane_index'] = sum(q['tab'] == p['tab'] for q in w.panes[:w.panes.index(p)])

def check(expression, expected, tabs=False):
    actual = [p['id'] for p in w.matching(expression, tabs)]
    assert actual == expected, (expression, actual, expected)

check('all', [10, 12, 15, 40])
check('(title:alpha OR title:beta) NOT env:TEST_A', [12])
check('not(title:alpha or (title:beta title:gamma))', [12, 15, 40])
check('cwd:"^/tmp/a b$" and cmdline:"^hello world$"', [10, 12, 15, 40])
check('cmdline:"python3 hello"', [])  # Patterns match argv entries individually.
check('env:TEST_[AB]=^yes$', [10, 12])
check('id:-1', [40])
check('id:-2', [])  # Relative to maximum ID, not the second live pane.
check('id:010', [])
check('pid:0110', [])
check('id:not-an-id', [])
check('num:-1', [10])
check('num:2', [12])
check('state:active', [10, 15, 40])
check('state:focused', [10])
check('state:parent_active', [10, 12, 40])
check('state:parent_focused', [10, 12])
check('state:focused_os_window', [10, 12, 15])
check('index:-1', [15], True)
check('index:3', [15], True)
check('TITLE: "alpha"', [10])
check('window_id:12', [10, 12], True)
check('window_title:beta', [10, 12], True)
check('title:beta', [10, 12], True)
check('env:TEST_A and env:TEST_B', [10, 12], True)
check('not env:TEST_A', [15, 40], True)
check('state:focused', [10, 12], True)
w.panes[1]['_foreground'] = [{'cwd': '/foreground'}]
check('cwd:^/foreground$', [12])

def targeted(**options):
    return [p['id'] for p in w.targets(Namespace(**options))]
assert targeted(match='id:10', match_tab='id:30') == [15]
assert targeted(all=True, exclude_active=True) == [12, 15, 40]
assert targeted(match='id:10', exclude_active=True) == []
for p in w.panes:
    p.update(last_focus=100-p['id'], tab_last_focus=100-p['tab'], neighbors=[0, 12, 0, 0],
             _metadata={'user_vars': {'role': 'builder'} if p['id'] == 12 else {}, 'needs_attention': p['id'] == 15})
check('recent:1', [12])
check('recent:100', [12])
check('recent:-1', [10])
check('recent:1', [15], True)
check('var:role=build', [12])
check('neighbor:right', [12])
check('session:.', [10, 12, 15, 40])
check('session:nonexistent', [])
check('state:needs_attention', [15])
check('state:overlay_parent', [])
for expression in ('', '(id:10', 'id:10)', 'id:10 or', 'title:"broken', 'unknown:x'):
    try:
        w.matching(expression)
    except ValueError:
        pass
    else:
        raise AssertionError(('invalid/unsupported expression accepted', expression))
print('Kitty matching: grouped grammar, tab witnesses, indices, process fields and focus states passed')
