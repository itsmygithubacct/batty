#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kitty OS-window groups route by stable IDs without including unrelated hosts."""
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import request
from control_paths import frontend_endpoints
from unix_socket import address as socket_address


def until(function):
    deadline = time.monotonic() + 12
    while True:
        value = function()
        if value:
            return value
        assert time.monotonic() < deadline, 'Window discovery deadline'
        time.sleep(.03)


with tempfile.TemporaryDirectory(prefix='bt-kitty-windows-') as directory:
    private = Path(directory)
    registry = private / ('controls-' * 18)
    registry.mkdir(mode=0o700)
    env = os.environ | {'BATTY_CONTROL_DIR': str(registry), 'XDG_STATE_HOME': str(private / 'state'),
                        'BATTY_KILIX_SKIP_INITIAL_RECOVERY': '1', 'BATTY_TRANSCRIPT_ENABLED': '0'}
    for name in ('BATTY_COMPAT_GROUP', 'BATTY_CONTROL', 'KITTY_LISTEN_ON'):
        env.pop(name, None)
    processes = []
    launched = set()

    def endpoints():
        return frontend_endpoints(registry)

    def kitten(endpoint, *arguments):
        result = subprocess.run([str(ROOT / 'batty-kitten'), '@', '--to', 'unix:' + endpoint, *arguments],
                                env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, (arguments, result.stderr)
        return result.stdout

    def peer_pid(endpoint):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
            with socket_address(endpoint) as address:
                connection.connect(address)
            return struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]

    try:
        processes.append(subprocess.Popen([str(ROOT / 'kilix'), '--', '/bin/cat'], env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        first = until(lambda: next((p for _, p, panes in endpoints() if panes), None))
        original = request(first, 'list')['panes'][0]['id']
        processes.append(subprocess.Popen([str(ROOT / 'kilix'), '--', '/bin/cat'], env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        other = until(lambda: next((p for _, p, panes in endpoints() if p != first and panes), None))
        assert len(json.loads(kitten(first, 'ls'))) == 1
        kitten(first, 'set-font-size', '--all', '14.25')
        new = int(kitten(first, 'launch', '--type=os-window', '--title', 'Window child', '--', '/bin/cat'))
        new_path = until(lambda: next((p for _, p, panes in endpoints() if any(x['id'] == new for x in panes)), None))
        launched.add(peer_pid(new_path))
        assert request(new_path, 'checkpoint')['appearance']['font_points'] == 14.25
        kitten(first, 'set-font-size', '--all', '+0.25')
        assert request(first, 'checkpoint')['appearance']['font_points'] == 14.5
        assert request(new_path, 'checkpoint')['appearance']['font_points'] == 14.5
        assert request(other, 'checkpoint')['appearance']['font_points'] != 14.5
        assert new_path not in (first, other) and new != original
        state = json.loads(kitten(first, 'ls'))
        assert len(state) == 2, state
        assert len({w['id'] for w in state}) == 2
        assert len(json.loads(kitten(other, 'ls'))) == 1
        assert len(json.loads(kitten(new_path, 'ls'))) == 2
        kitten(first, 'focus-window', '-m', f'id:{new}')
        kitten(first, 'send-text', '-m', f'id:{new}', 'WINDOW-ROUTE\\n')
        until(lambda: 'WINDOW-ROUTE' in request(new_path, 'dump', new))
        assert 'WINDOW-ROUTE' in kitten(first, 'get-text', '-m', f'id:{new}')
        assert 'WINDOW-ROUTE' not in request(first, 'dump', original)
        tab = request(new_path, 'list')['panes'][0]['tab']
        page = int(kitten(first, 'launch', '--type=tab', '-m', f'id:{tab}', '--', '/bin/cat'))
        assert page in {p['id'] for p in request(new_path, 'list')['panes']}
        # One request per matched OS window, even if it contains several tabs.
        kitten(first, 'resize-os-window', '-m', 'all', '--unit=pixels', '--width=700', '--height=500')
        kitten(first, 'resize-os-window', '-m', 'all', '--unit=pixels', '--incremental', '--width=-8')
        for target in (first, new_path):
            assert request(target, 'list')['panes'][0]['os_window_width'] == 692
        cell = request(new_path, 'list')['panes'][0]['cell_width']
        kitten(first, 'resize-os-window', '-m', f'id:{new}', '--width=62')
        assert request(new_path, 'list')['panes'][0]['os_window_width'] == 62 * cell
        kitten(first, 'resize-os-window', '-m', f'id:{page}', '--action=hide')
        assert not request(new_path, 'geometry', page)['visible']
        kitten(first, 'resize-os-window', '-m', f'id:{page}', '--action=toggle-visibility')
        assert request(new_path, 'geometry', page)['visible']
        kitten(first, 'close-window', '-m', f'id:{new}')
        kitten(first, 'close-window', '-m', f'id:{page}')
        until(lambda: len(json.loads(kitten(first, 'ls'))) == 1)
        print('Kitty windows: distinct IDs, grouped discovery, cross-window commands, unrelated hosts excluded')
    finally:
        # Every endpoint is beneath this test's private registry. Include a
        # frontend that started before its launch response timed out.
        for _, endpoint, _ in endpoints():
            try:
                launched.add(peer_pid(endpoint))
            except OSError:
                pass
        for pid in launched:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for process in processes:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        # Generated owners need their recovery directory while recording a
        # deliberate closure. Stop them before this fixture removes that tree.
        for path in Path(env['BATTY_TEST_SESSION_DIR']).glob('kilix-auto-*.sock'):
            result = subprocess.run([str(ROOT / 'batty'), '--terminate', path.stem,
                                     '--session-dir', str(path.parent)], env=env,
                                    capture_output=True, text=True, timeout=10)
            assert not path.exists(), result.stderr
