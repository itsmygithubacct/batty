#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exercise the public pane/tab commands from a real, persistent PTY."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import request

report = Path(sys.argv[1])
endpoint = os.environ['BATTY_CONTROL']
# A host command must select Batty even if the parent came from another host.
environment = os.environ | {'KILIX_KITTEN': '/no-foreign-adapter',
                            'KITTY_LISTEN_ON': 'unix:/no-foreign-socket',
                            'KITTY_WINDOW_ID': '1', 'KITTY_PID': '1',
                            'BATTY_SHELL': '/bin/cat'}


def cli(*arguments, success=True):
    print('kilix', *arguments[:2], flush=True)
    result = subprocess.run([str(ROOT / 'kilix'), *map(str, arguments)], env=environment,
                            capture_output=True, text=True, timeout=20)
    assert (result.returncode == 0) == success, (arguments, result.stdout, result.stderr)
    assert 'Traceback' not in result.stderr, result.stderr
    return result.stdout if success else result.stderr


def listing():
    return {pane['id']: pane for pane in json.loads(cli('pane', 'list', '--json'))}


def wait_text(pane, expected):
    deadline = time.monotonic() + 5
    while True:
        text = cli('pane', 'read', 'pane:' + str(pane), '--extent=all')
        if expected in text:
            return text
        assert time.monotonic() < deadline, repr(text)
        time.sleep(.02)


try:
    initial = listing()
    me, = [p for p in initial.values() if p['is_self']]
    identity, own_tab = me['id'], me['tab_id']
    assert 'pane quad' in cli('pane') and 'tab move' in cli('tab')
    assert set(listing()) == set(initial)
    assert str(identity) in cli('pane', 'list', '--tree')
    right = int(cli('pane', 'right', '--title', 'CLI café', '--porcelain', '--', '/bin/cat'))
    assert listing()[right]['tab_id'] == own_tab
    cli('pane', 'send', 'CLI café', 'CLI 世界 text', '--submit')
    wait_text(right, 'CLI 世界 text')
    receipt = json.loads(cli('pane', 'resize', 'CLI café', '--delta-columns=2', '--json'))
    assert receipt['observed'] == receipt['before'] + 2
    cli('pane', 'resize', 'CLI café', '--columns', receipt['before'])
    duplicate = int(cli('pane', 'left', '--title', 'CLI café', '--porcelain', '--', '/bin/cat'))
    assert 'matches 2 panes' in cli('pane', 'send', 'CLI café', 'SHOULD-NOT-ARRIVE', success=False)
    for pane in (right, duplicate):
        assert 'SHOULD-NOT-ARRIVE' not in cli('pane', 'read', 'pane:' + str(pane))
    cli('pane', 'focus', 'pane:' + str(right))
    assert request(endpoint, 'info', right)['panes'][0]['active']
    cli('pane', 'close', 'pane:' + str(duplicate))
    cli('pane', 'close', 'CLI café')
    assert set(listing()) == set(initial)

    # A literal argv after -- must retain spaces, metacharacters and options.
    marker = report.parent / 'must-not-exist'
    literal = f'café; touch {marker}'
    command = 'import os,sys;print("CLI-ARGV:"+repr(sys.argv[1:]),flush=True);input()'
    new = int(cli('tab', 'new', '--title', 'CLI new page', '--cwd', str(report.parent),
                  '--porcelain', '--', sys.executable, '-c', command, literal, '--title=child'))
    child = listing()[new]
    assert child['cwd'] == str(report.parent)
    wait_text(new, "'--title=child'")
    assert not marker.exists()
    tab = child['tab_id']
    target = 'tab:' + str(tab)
    cli('tab', 'rename', 'CLI renamed', '--target', target)
    tabs = json.loads(cli('tab', 'list', '--json'))
    assert next(t for t in tabs if t['id'] == tab)['title'] == 'CLI renamed'
    cli('tab', 'focus', target)
    cli('tab', 'left')
    assert request(endpoint, 'info', identity)['panes'][0]['active']
    cli('tab', 'right')
    assert request(endpoint, 'info', new)['panes'][0]['active']
    before = [t['id'] for t in json.loads(cli('tab', 'list', '--json'))]
    cli('tab', 'move', 'left')
    moved = [t['id'] for t in json.loads(cli('tab', 'list', '--json'))]
    assert moved.index(tab) == before.index(tab) - 1
    cli('tab', 'move', 'right')
    assert [t['id'] for t in json.loads(cli('tab', 'list', '--json'))] == before
    assert cli('tab', 'focus', 'tab:99999999', success=False)
    cli('fullscreen')
    assert request(endpoint, 'info', identity)['panes'][0]['os_window_fullscreen']
    cli('fullscreen')
    assert not request(endpoint, 'info', identity)['panes'][0]['os_window_fullscreen']
    cli('tab', 'close', target)
    assert new not in listing()

    legacy = int(cli('new-tab', '--title', 'CLI legacy tab', '--cwd', report.parent,
                     sys.executable, '-c', command, '--', literal, '--tab-title=child').split()[-1])
    wait_text(legacy, "'--tab-title=child'")
    assert not marker.exists()
    legacy_tab = listing()[legacy]['tab_id']
    assert next(t for t in json.loads(cli('tab', 'list', '--json'))
                if t['id'] == legacy_tab)['title'] == 'CLI legacy tab'
    cli('tab', 'close', 'tab:' + str(legacy_tab))
    alias = int(cli('split', 'right', '--target', identity, '--pane-title', 'CLI alias',
                    sys.executable, '-c', command, '--window=child').split()[-1])
    wait_text(alias, "'--window=child'")
    assert listing()[alias]['tab_id'] == own_tab
    cli('pane', 'close', 'CLI alias')
    cli('new-tab', '--not-a-launch-option', success=False)
    assert set(listing()) == set(initial)

    shell = int(cli('tab', 'new', '--porcelain', 'printf CLI-SHELL-LINE; exec /bin/cat'))
    wait_text(shell, 'CLI-SHELL-LINE')
    cli('tab', 'close', 'tab:' + str(listing()[shell]['tab_id']))
    held = int(cli('pane', 'below', '--hold', '--title', 'CLI held', '--porcelain',
                   '--', '/bin/sh', '-c', 'exit 7'))
    wait_text(held, 'Process exited with status 7')
    assert request(endpoint, 'info', held)['panes'][0]['exit_status'] is None
    cli('pane', 'send', 'CLI held', '', '--submit')
    deadline = time.monotonic() + 5
    while request(endpoint, 'info', held)['panes'][0]['exit_status'] is None:
        assert time.monotonic() < deadline
        time.sleep(.02)
    cli('pane', 'close', 'CLI held')
    # Refuse undersized quads without creating a partial layout, then retry
    # with enough terminal rows for four usable panes.
    assert 'needs at least' in cli('pane', 'quad', '--porcelain', success=False)
    assert set(listing()) == set(initial)
    subprocess.run([str(ROOT / 'batty-kitten'), '@', 'resize-os-window', '--self',
                    '--unit=pixels', '--width=1000', '--height=900'], check=True,
                   capture_output=True, text=True, timeout=6)
    deadline = time.monotonic() + 5
    while listing()[identity]['lines'] < 24:
        assert time.monotonic() < deadline
        time.sleep(.02)
    quad = [int(value) for value in cli('pane', 'quad', '--porcelain').splitlines()]
    assert len(quad) == 3 and len(set(quad)) == 3
    assert all(listing()[pane]['tab_id'] == own_tab for pane in quad)
    for pane in quad:
        cli('pane', 'close', 'pane:' + str(pane))
    assert set(listing()) == set(initial)
    result = {'passed': True, 'self': identity}
except Exception:
    result = {'passed': False, 'error': traceback.format_exc()}
temporary = report.with_suffix('.tmp')
temporary.write_text(json.dumps(result))
temporary.replace(report)
input()
