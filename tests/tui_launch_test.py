#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check pinned text-desktop launch isolation and Batty page routing."""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import kilix_tui_launch as tui  # noqa: E402

with tempfile.TemporaryDirectory(prefix='bt-tui-launch-') as temporary:
    base = Path(temporary)
    (base / 'storage').mkdir(mode=0o700)
    checkout = base / 'storage/data/desktop-apps/kilix-tui-utils'
    executable = checkout / '.runtime/bin/kilix-tui'
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/sh\n')
    entry = checkout / 'kilix-tui/main.py'
    entry.parent.mkdir()
    entry.write_text('def main(argv): return 0\n')
    env = {'BATTY_KILIX_STORAGE_HOME': str(base / 'storage'),
           'KILIX_HOME': str(base / 'foreign-kilix'),
           'GPU_TERMINAL_SOURCE_HOME': str(base / 'foreign-sources'),
           'KILIX_RC_PASSWORD_FILE': str(base / 'foreign-password')}
    with patch.dict(os.environ, env), \
            patch.object(tui.app, 'ensure_application', return_value=str(executable)), \
            patch.object(tui.os, 'execve') as execute:
        assert tui.main(['--status']) == 0
        child = execute.call_args.args[1]
        selected = execute.call_args.args[2]
        assert child[-2:] == [str(checkout), '--status']
        assert selected['KILIX_HOME'] == str(ROOT / 'third_party/kilix-desktop/src')
        assert selected['GPU_TERMINAL_SOURCE_HOME'] == str(ROOT)
        assert selected['KILIX_STORAGE_HOME'] == str(base / 'storage')
        assert 'KILIX_RC_PASSWORD_FILE' not in selected
    with patch.dict(os.environ, env), \
            patch.object(tui.app, 'ensure_application', return_value=str(executable)), \
            patch.object(tui, 'inside_batty', return_value=True), \
            patch.object(tui.os, 'execv') as execute:
        assert tui.main([]) == 0
        command = execute.call_args.args[1]
        assert command[:6] == [str(ROOT / 'kilix'), 'launch', '--type=tab',
                               '--self', '--tab-title', 'Kilix TUI']
        assert f'GPU_TERMINAL_SOURCE_HOME={ROOT}' in command

print('PASS pinned TUI launch: private package, Batty facts and page routing')

# The menu must not offer stack installers absent from this host, but ordinary
# local utilities and the pinned manual are still usable.
from types import SimpleNamespace
import kilix_tui_entry as entry
with tempfile.TemporaryDirectory(prefix='bt-tui-menu-') as temporary:
    checkout = Path(temporary)
    manual_path = checkout / 'manual.py'
    manual_path.write_text('')
    labels = ['OS control', 'Update the stack', 'Update and restart desktop',
              'Reinstall dependencies', 'Change password', 'Manual']
    registry = SimpleNamespace(SECTIONS={'System': tuple(SimpleNamespace(label=x) for x in labels)},
                               Plan=lambda argv, verb: SimpleNamespace(argv=argv, verb=verb))
    desk = SimpleNamespace(State=SimpleNamespace(DESKTOP_CHOICES=(('95', '95'), ('unsupported', '?'))),
                           SECTIONS=('System', 'Power'), _place_summary=lambda state: '')
    modules = {'kilix_desk': SimpleNamespace(desk=desk, facts=SimpleNamespace(),
                registry=registry, sources=SimpleNamespace(), manual=SimpleNamespace(PATH=str(manual_path))),
               'kilix_tui': SimpleNamespace(kitty_rc=SimpleNamespace())}
    with patch.dict(sys.modules, modules):
        entry.adapt(checkout)
        assert [item.label for item in registry.SECTIONS['System']] == ['Change password', 'Manual']
        assert desk.State.DESKTOP_CHOICES == (('95', '95'),)
        assert 'Power' not in desk.SECTIONS
        item = SimpleNamespace(label='Manual', command='', kilix=(), sibling='', source='',
                               topic='recovery', verb='report')
        assert registry.resolve(item).argv[-2:] == (str(manual_path), 'recovery')
        item = SimpleNamespace(label='Change password', command='passwd', kilix=(), sibling='',
                               source='', topic='', verb='report')
        with patch('shutil.which', return_value='/usr/bin/passwd'):
            assert registry.resolve(item).argv == ('/usr/bin/passwd',)
print('PASS TUI host menu: supported provider, manual and password utility; no unavailable stack update')
