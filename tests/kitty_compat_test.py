#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kitty command interoperability against live local and persistent PTYs."""
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import LIMIT, request


def until(function):
    deadline = time.monotonic() + 5
    while True:
        value = function()
        if value:
            return value
        assert time.monotonic() < deadline, 'PTY state deadline'
        time.sleep(.02)


with tempfile.TemporaryDirectory(prefix='bt-kitten-') as directory:
    private = Path(directory)
    (private / 'unsafe').mkdir(mode=0o755)
    (private / 'unsafe').chmod(0o755)
    path = str(private / 'rw.sock')
    env = os.environ | {'BATTY_CONTROL_TEST_DIR': directory, 'BATTY_CONTROL': path,
                        'KITTY_LISTEN_ON': 'batty', 'BATTY_TRANSCRIPT_ENABLED': '0'}
    process = subprocess.Popen([env['BATTY_BASH'], '--noprofile', '--norc', 'tests/control.bash'],
                               cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([process.stdout], [], [], 10)[0], 'Controller readiness deadline'
        first, _ = map(int, process.stdout.readline().split())

        def kitten(*arguments, endpoint=path, success=True, data=None):
            result = subprocess.run([str(ROOT / 'batty-kitten'), '@', '--to', 'unix:' + endpoint,
                                     '--password-file', str(private / 'unused-password'), *arguments],
                                    env=env, input=data, capture_output=True, text=True, timeout=8)
            assert (result.returncode == 0) == success, (arguments, result.stdout, result.stderr)
            return result.stdout if success else result.stderr

        def panes():
            return {p['id']: p for p in request(path, 'list')['panes']}

        def info(pane):
            return request(path, 'info', pane)['panes'][0]

        assert json.loads(kitten('ls'))[0]['tabs'][0]['windows'][0]['id'] == first
        assert 'calling pane' in kitten('ls', '--self', success=False)
        assert 'No matching' in kitten('focus-window', '-m', 'id:9999999', success=False)
        assert kitten('close-window', '-m', 'id:9999999', '--ignore-no-match') == ''
        assert 'No matching' in kitten('close-window', '-m', 'id:9999999', success=False)
        kitten('set-window-title', '-m', f'id:{first}', 'Local pane')
        kitten('send-text', '-m', 'title:"^Local pane$"', 'héllo\\t世界\\n')
        until(lambda: 'héllo' in request(path, 'dump', first))
        assert '世界' in kitten('get-text', '-m', f'id:{first}')
        assert kitten('get-text', '-m', f'id:{first}', '--extent=selection') == ''
        kitten('focus-window', '-m', f'id:{first}')
        cwd = private / 'working directory with spaces'
        cwd.mkdir()
        code = ('import sys;print("HISTORY-FIRST",flush=True);'
                '[print("line-%d"%i) for i in range(90)];'
                'print("\\x1b[31mRED-MARKER\\x1b[0m",flush=True);'
                '[(print("GOT:"+line.rstrip(),flush=True)) for line in sys.stdin]')
        new = int(kitten('launch', '--type=tab', '--cwd', str(cwd), '--title', 'Capture café',
                         '--tab-title', 'SDK page', '--env', 'BATTY_COMPAT_TEST=literal value',
                         '--', sys.executable, '-u', '-c', code))
        until(lambda: 'RED-MARKER' in request(path, 'dump', new))
        live = json.loads(kitten('ls', '--all-env-vars', '-m', f'id:{new}'))[0]['tabs'][0]
        assert live['title'] == 'SDK page'
        child = live['windows'][0]
        assert child['title'] == 'Capture café' and child['cwd'] == str(cwd)
        assert child['env']['BATTY_COMPAT_TEST'] == 'literal value'
        screen = kitten('get-text', '-m', f'id:{new}')
        assert 'RED-MARKER' in screen and 'HISTORY-FIRST' not in screen, screen
        assert 'HISTORY-FIRST' in kitten('get-text', '-m', f'id:{new}', '--extent=all')
        ansi = kitten('get-text', '-m', f'id:{new}', '--ansi', '--add-cursor')
        assert '\x1b[' in ansi and 'RED-MARKER' in ansi and ansi.endswith('H'), repr(ansi)
        watched = subprocess.run([str(ROOT / 'kilix'), 'watch', '--socket', path, '--once',
                                  '--ansi', '--extent=all', str(new)], env=env,
                                 capture_output=True, text=True, timeout=5)
        assert watched.returncode == 0 and 'HISTORY-FIRST' in watched.stdout and '\x1b[' in watched.stdout, watched.stderr
        dumped = subprocess.run([str(ROOT / 'battyctl'), '--socket', path, 'dump', str(new),
                                 '--extent=screen', '--add-cursor'], env=env,
                                capture_output=True, text=True, timeout=5)
        assert dumped.returncode == 0 and 'HISTORY-FIRST' not in dumped.stdout and dumped.stdout.endswith('H'), dumped.stderr
        kitten('send-text', '-m', 'env:BATTY_COMPAT_TEST="literal value"', 'Unicode:é界\\n')
        until(lambda: 'GOT:Unicode:é界' in request(path, 'dump', new))
        kitten('send-text', '-m', f'id:{new}', '--stdin', data='literal\\n\n')
        until(lambda: 'GOT:literal\\n' in request(path, 'dump', new))
        kitten('focus-window', '-m', f'id:{first}')
        split = int(kitten('launch', '--type=window', f'--next-to=id:{new}', '--match', f'id:{live["id"]}', '--location=vsplit-before',
                           '--keep-focus', '--', '/bin/cat'))
        state = panes()
        assert state[split]['tab'] == state[new]['tab'] != state[first]['tab']
        assert state[first]['active']
        kitten('focus-window', '-m', f'id:{split}')
        state = until(lambda: (p := panes())[split]['x'] < p[new]['x'] and p)
        before = state[split]['cols']
        rows = state[split]['rows']
        layout = request(path, 'checkpoint')['layout_hex']
        kitten('resize-window', '-m', f'id:{split}', '--increment=0')
        assert request(path, 'checkpoint')['layout_hex'] == layout
        kitten('resize-window', '-m', f'id:{split}', '--axis=horizontal', '--increment=3')
        until(lambda: panes()[split]['cols'] == before + 3)
        assert panes()[split]['rows'] == rows
        stable = panes()[split]
        kitten('resize-window', '-m', f'id:{split}', '--axis=horizontal', '--increment=1000', success=False)
        assert panes()[split]['cols'] == stable['cols']
        kitten('resize-window', '-m', f'id:{split}', '--axis=reset')
        tab = state[split]['tab']
        kitten('goto-layout', '-m', f'id:{tab}', 'stack')
        assert info(split)['layout'] == 'stack'
        kitten('goto-layout', '-m', f'id:{tab}', 'splits')
        kitten('set-tab-title', '-m', f'id:{tab}', 'Renamed page')
        assert info(new)['page_title'] == 'Renamed page'
        old_index = info(split)['page_index']
        kitten('action', 'move_tab_backward')
        assert info(split)['page_index'] != old_index and info(split)['tab'] == tab
        kitten('action', 'move_tab_forward')
        assert info(split)['page_index'] == old_index
        kitten('resize-os-window', '--action=toggle-fullscreen')
        assert info(split)['os_window_fullscreen']
        kitten('resize-os-window', '--action=normal')
        assert not info(split)['os_window_fullscreen']
        for args in [('goto-layout', 'grid'), ('resize-window', '--increment=2'),
                     ('action', 'move_tab_forward'), ('resize-os-window', '--action=fullscreen')]:
            assert 'read-only' in kitten(*args, endpoint=str(private / 'ro.sock'), success=False)
        assert 'scope' in kitten('action', 'move_tab_forward', endpoint=str(private / 'scope-input.sock'), success=False)
        assert 'héllo' in kitten('get-text', endpoint=str(private / 'scope-view.sock'))
        for payload in (b'\3', b'\xff', b'\0\0'):
            try:
                request(path, 'dump', first, payload)
                raise AssertionError('Invalid text flags accepted')
            except RuntimeError as error:
                assert 'Malformed' in str(error)
        # Calling-pane resolution follows the PTY process even when a different
        # page owns focus. No inherited numeric environment hint is trusted.
        own_file = private / 'self.json'
        own_code = ('import json,subprocess,sys;input();'
                    'p=subprocess.run([sys.argv[1],"@","ls","--self"],capture_output=True,text=True);'
                    'open(sys.argv[2],"w").write(p.stdout);input()')
        own = int(kitten('launch', '--type=tab', '--', sys.executable, '-c', own_code,
                         str(ROOT / 'batty-kitten'), str(own_file)))
        kitten('focus-window', '-m', f'id:{first}')
        request(path, 'send', own, b'go\n')
        until(lambda: own_file.exists() and own_file.stat().st_size)
        own_state = json.loads(own_file.read_text())
        assert own_state[0]['tabs'][0]['windows'][0]['id'] == own
        assert own_state[0]['tabs'][0]['windows'][0]['is_self']
        kitten('close-tab', '-m', f'id:{tab}')
        assert new not in panes() and split not in panes()
        kitten('close-window', '-m', f'id:{own}')
        # Forced bracketed paste must preserve arbitrary escapes while removing
        # end markers, including markers assembled by stripping a nested one.
        ready, received, source = private / 'raw-ready', private / 'raw-input', private / 'paste'
        code = ('import os,sys,tty;from pathlib import Path;tty.setraw(0);'
                'output=open(sys.argv[2],"ab",buffering=0);Path(sys.argv[1]).touch();'
                '\nwhile True:\n data=os.read(0,131072)\n if not data:break\n output.write(data)')
        reader = int(kitten('launch', '--type=tab', '--', sys.executable, '-c', code,
                            str(ready), str(received)))
        until(ready.exists)
        source.write_bytes(b'RAW:\x1b[31mred\x1b[0m\x1b[2\x1b[201~01~|end\x9b201~')
        expected = b'\x1b[200~RAW:\x1b[31mred\x1b[0m|end\x1b[201~'
        kitten('send-text', '-m', f'id:{reader}', '--bracketed-paste=enable', '--from-file', str(source))
        until(lambda: received.stat().st_size >= len(expected))
        assert received.read_bytes() == expected
        source.write_bytes(b'\x1b[201~' * (LIMIT // 6 + 10))
        assert 'packet limit' in kitten('send-text', '-m', f'id:{reader}', '--bracketed-paste=enable',
                                       '--from-file', str(source), success=False)
        assert received.read_bytes() == expected
        kitten('close-window', '-m', f'id:{reader}')
        report = private / 'sdk.json'
        client = int(kitten('launch', '--type=tab', '--env', f'KILIX_KITTEN={ROOT / "batty-kitten"}',
                            '--env', f'PYTHONPATH={ROOT / "third_party/kilix-desktop/src/config"}',
                            '--', sys.executable, str(ROOT / 'tests/kitty_sdk_client.py'), str(report)))
        deadline = time.monotonic() + 60
        while not report.exists():
            assert time.monotonic() < deadline, request(path, 'dump', client)
            time.sleep(.05)
        result = json.loads(report.read_text())
        assert result['passed'], result.get('error')
        assert result['self'] == client
        kitten('close-window', '-m', f'id:{client}')
        report = private / 'cli.json'
        client = int(kitten('launch', '--type=tab', '--', sys.executable,
                            str(ROOT / 'tests/kilix_pane_cli_client.py'), str(report)))
        deadline = time.monotonic() + 180
        while not report.exists():
            assert time.monotonic() < deadline, request(path, 'dump', client)
            time.sleep(.05)
        result = json.loads(report.read_text())
        assert result['passed'], result.get('error')
        assert result['self'] == client
        kitten('close-window', '-m', f'id:{client}')
        print('Kitty compatibility: live discovery, input, capture, launch, resize, layout, page order, access policy')
    finally:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        assert process.returncode in (0, -15), process.stderr.read()
