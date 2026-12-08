#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exercise Kitty transient views and no-terminal actions through the public adapters."""
import json
import os
import socket
import struct
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from Xlib import X, display
from control import OPERATIONS, request
from unix_socket import address
from control_paths import frontend_endpoints


def until(probe):
    limit = time.monotonic() + 12
    while time.monotonic() < limit:
        result = probe()
        if result:
            return result
        time.sleep(.04)
    raise AssertionError(f'timed out waiting for {probe}')


with tempfile.TemporaryDirectory(prefix='bt-launch-') as area:
    private = Path(area)
    registry = private / 'controls'
    registry.mkdir(mode=0o700)
    sessions = Path(os.environ['BATTY_TEST_SESSION_DIR']).resolve(strict=True)
    assert not any(sessions.glob('*.sock')), 'The launch fixture needs its own session directory'
    env = os.environ | {'BATTY_SESSION_DIR': str(sessions), 'BATTY_CONTROL_DIR': str(registry), 'XDG_STATE_HOME': str(private / 'state'),
                        'BATTY_TRANSCRIPT_ENABLED': '0', 'BATTY_KILIX_SKIP_INITIAL_RECOVERY': '1'}
    config = private / 'config.bash'
    config.write_text('kilix_on_ready() {\n'
                      '  batty workspace listen "$1" "$BATTY_SCOPE_FIXTURE/read.sock" --pane "$2" --read-only\n'
                      '  batty workspace listen "$1" "$BATTY_SCOPE_FIXTURE/input.sock" --pane "$2"\n'
                      '}\n')
    env.update(BATTY_KILIX_CONFIG=str(config), BATTY_SCOPE_FIXTURE=str(private))
    foreground = private / 'foreground'
    foreground.mkdir()
    command = ['/bin/bash', '--noprofile', '--norc', '-mc',
               '(cd "$1" && exec /bin/cat); exit $?', 'fixture', str(foreground)]
    with subprocess.Popen([str(ROOT / 'kilix'), '--', *command], cwd=private, env=env) as host:
        try:
            path = until(lambda: next((p for _, p, panes in frontend_endpoints(registry) if panes), None))
            def panes():
                return request(path, 'list')['panes']

            def kitten(*args, success=True):
                result = subprocess.run([str(ROOT / 'batty-kitten'), '@', '--to', 'unix:' + path, *args],
                                        env=env, capture_output=True, text=True, timeout=8)
                assert (result.returncode == 0) == success, (args, result.stdout, result.stderr)
                return result.stdout

            base, = panes()
            xid = int(subprocess.check_output(['xdotool', 'search', '--onlyvisible', '--pid', str(host.pid)],
                                              timeout=5).splitlines()[0])
            connection = display.Display()
            window = connection.create_resource_object('window', xid)
            rect = request(path, 'geometry', base['id'])
            left, top = rect['render_rect'][:2]
            cell_width, cell_height = rect['cell_size']
            def first_line_pixels():
                # Skip the cursor cell. Only glyphs in the terminal content can change these pixels.
                return window.get_image(left + cell_width, top, 12 * cell_width, cell_height,
                                        X.ZPixmap, 0xffffffff).data
            empty = first_line_pixels()
            request(path, 'send', base['id'], b'underlying-text\n')
            until(lambda: first_line_pixels() != empty)
            original_pixels = first_line_pixels()
            overlay = int(kitten('launch', '--type=overlay', '--window-title', 'TOP', '--', '/bin/cat'))
            lower, upper = sorted(panes(), key=lambda p: p['active'])
            assert upper['id'] == overlay and upper['visible'] and not upper['persistent']
            assert not lower['visible'] and lower['pid'] == base['pid'] and upper['tab'] == lower['tab']
            saved, = request(path, 'checkpoint')['panes']
            assert saved['id'] == base['id'] and saved['active'] and saved['tab_active']
            tab, = json.loads(kitten('ls'))[0]['tabs']
            group, = tab['layout_state']['all_windows']['window_groups']
            assert group['window_ids'] == [base['id'], overlay]
            until(lambda: first_line_pixels() == empty)
            subprocess.run(['xdotool', 'windowfocus', '--sync', str(xid)], check=True, timeout=5)
            subprocess.run(['xdotool', 'type', 'overlay-only'], check=True, timeout=5)
            subprocess.run(['xdotool', 'key', 'Return'], check=True, timeout=5)
            until(lambda: 'overlay-only' in request(path, 'dump', overlay))
            until(lambda: first_line_pixels() not in (empty, original_pixels))
            assert 'overlay-only' not in request(path, 'dump', base['id'])
            kitten('resize-os-window', '--unit=pixels', '--width=744', '--height=490')
            until(lambda: next(p for p in panes() if p['id'] == overlay)['cols'] != upper['cols'])
            request(path, 'send', overlay, b'\x04')
            until(lambda: len(panes()) == 1)
            restored, = panes()
            assert restored['active'] and restored['visible'] and restored['pid'] == base['pid']
            assert 'underlying-text' in request(path, 'dump', base['id'])
            until(lambda: first_line_pixels() == original_pixels)
            connection.close()

            neighbor = int(kitten('launch', '--type=window', '--keep-focus', '--', '/bin/cat'))
            other_tab = int(kitten('launch', '--type=tab', '--keep-focus', '--', '/bin/cat'))
            neighbor_bounds = request(path, 'geometry', neighbor)['render_rect']
            base_bounds = request(path, 'geometry', base['id'])['render_rect']
            broadcast = int(kitten('launch', '--type=overlay', '--allow-remote-control', '--window-title', 'BROADCAST',
                                   'kitty', '+kitten', 'broadcast', '--match-tab', 'state:focused'))
            until(lambda: 'Broadcast to' in request(path, 'dump', broadcast))
            assert request(path, 'geometry', broadcast)['render_rect'] == base_bounds
            assert request(path, 'geometry', neighbor)['render_rect'] == neighbor_bounds
            request(path, 'send', broadcast, b'broadcast-text\n')
            until(lambda: 'broadcast-text' in request(path, 'dump', base['id']))
            until(lambda: 'broadcast-text' in request(path, 'dump', neighbor))
            assert 'broadcast-text' not in request(path, 'dump', other_tab)
            request(path, 'send', broadcast, b'\x04')
            until(lambda: len(panes()) == 3)
            for extra in (neighbor, other_tab):
                kitten('close-window', '-m', f'id:{extra}')
            subprocess.run(['xdotool', 'key', 'ctrl+alt+b'], check=True, timeout=5)
            shortcut = until(lambda: next((p['id'] for p in panes() if p['id'] != base['id']), None))
            until(lambda: 'Ctrl+D' in request(path, 'dump', shortcut))
            request(path, 'send', shortcut, b'\x04')
            until(lambda: len(panes()) == 1)
            output = private / 'result'
            literal = '$(touch BAD) ; * "quoted"'
            fixture = private / 'action'
            fixture.write_text('#!/bin/sh\n/bin/sleep .2\n/bin/printf "%s\\n" "$PWD" "$1" "$KITTY_WINDOW_ID" "${BATTY_CONTROL:-unset}" > "$2"\n')
            fixture.chmod(0o700)
            assert kitten('launch', '--type=background', '--', str(fixture), literal, str(output)) == ''
            until(output.exists)
            assert output.read_text().splitlines() == [str(foreground), literal, str(base['id']), 'unset']
            granted = private / 'granted'
            kitten('launch', '--type=background', '--allow-remote-control', '--', str(fixture), literal, str(granted))
            until(granted.exists)
            assert granted.read_text().splitlines()[-1] == path
            for socket_name, message in (('read.sock', 'read-only'), ('input.sock', 'outside pane scope')):
                scoped = private / socket_name
                assert 'background' not in request(str(scoped), 'ping')['operations']
                for mode in ('background', 'overlay'):
                    denied = subprocess.run([str(ROOT / 'batty-kitten'), '@', '--to', 'unix:' + str(scoped),
                                             'launch', '--type=' + mode, '--', '/bin/sleep', '2'],
                                            capture_output=True, text=True, env=env, timeout=8)
                    assert denied.returncode and message in denied.stderr, denied.stderr
            kitten('launch', '--type=background', '--', str(private / 'missing'), success=False)
            broken = private / 'broken'
            broken.write_text('#!/no/such/fixture-interpreter\n')
            broken.chmod(0o700)
            kitten('launch', '--type=background', '--', str(broken), success=False)
            assert panes()[0]['id'] == base['id'] and len(panes()) == 1
            # Drop the reply channel before sending a valid launch. A child started
            # in this interval must be stopped before it completes its action.
            cancelled = private / 'cancelled'
            fields = [str(foreground), str(fixture), '', str(fixture), literal, str(cancelled)]
            packet = struct.pack('<4sB3xQ', b'BTC1', OPERATIONS['background'], base['id'])
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
                with address(path) as endpoint:
                    client.connect(endpoint)
                client.shutdown(socket.SHUT_RD)
                client.sendall(packet + b'\0'.join(map(os.fsencode, fields)) + b'\0')
                time.sleep(.5)
            assert not cancelled.exists()
            inactive_output = private / 'inactive'
            caller = private / 'caller'
            caller.write_text('#!/bin/sh\n"$1" @ launch --type=background -- "$2" caller "$3"\nexec /bin/cat\n')
            caller.chmod(0o700)
            inactive = int(kitten('launch', '--type=window', '--keep-focus', '--', str(caller),
                                  str(ROOT / 'batty-kitten'), str(fixture), str(inactive_output)))
            until(inactive_output.exists)
            assert inactive_output.read_text().splitlines() == [str(foreground), 'caller', str(inactive), 'unset']
            assert next(p for p in panes() if p['active'])['id'] == base['id']
            kitten('launch', '--type=overlay', '--cwd=current', 'kilix', 'switch', '--scope', 'page')
            subprocess.run(['xdotool', 'key', 'Down', 'Return'], check=True, timeout=5)
            until(lambda: next(p for p in panes() if p['active'])['id'] == inactive)
            kitten('launch', '--type=overlay', '--cwd=current', 'kilix', 'switch', '--scope', 'all')
            choices = request(path, 'pane-center-state')
            assert choices['open'] and set(choices['ids']) == {base['id'], inactive}
            assert len(panes()) == 2
            subprocess.run(['xdotool', 'key', 'Escape'], check=True, timeout=5)
            kitten('close-window', '-m', f'id:{inactive}')
            sleeping = int(kitten('launch', '--type=overlay', '--', '/bin/sleep', '60'))
            sleeping_pid = next(p['pid'] for p in panes() if p['id'] == sleeping)
            host.terminate()
            host.wait(timeout=10)
            until(lambda: not Path(f'/proc/{sleeping_pid}').exists())
            assert Path(f'/proc/{base["pid"]}').exists()
            print('PASS overlay, broadcast, switch and background launch')
        finally:
            host.terminate()
            host.wait(timeout=10)
            # Keep recovery storage alive while the persistent owner records its closure.
            for sock in sessions.glob('kilix-auto-*.sock'):
                subprocess.run([str(ROOT / 'batty'), '--terminate', sock.stem, '--session-dir', str(sessions)],
                               check=True, env=env, timeout=8)
