#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Page/split frontend through batty; usable on isolated X11 or Wayland displays."""
import json
import os
from pathlib import Path
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import request


def wait_for(check):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.01)
    raise AssertionError('Workspace launcher deadline')


with tempfile.TemporaryDirectory(prefix='bt-workspace-launch-') as directory:
    private = Path(directory)
    settings = private / 'settings'
    settings.write_text('KILIX_TRANSCRIPT=off\nKILIX_CHROME_TAB_BAR_EDGE=top\n')
    env = os.environ | {
        'BATTY_OFFLINE': '1', 'BATTY_CONFIG': '/dev/null', 'BATTY_KILIX_CONFIG': '/dev/null',
        'BATTY_CONTROL_DIR': str(private / 'registry'), 'BATTY_SESSION_DIR': str(private / 'sessions'),
        'BATTY_KILIX_STORAGE_HOME': str(private / 'storage'), 'XDG_STATE_HOME': str(private / 'state'),
        'GPU_TERMINAL_SETTINGS_FILE': str(settings), 'BATTY_TRANSCRIPT_ENABLED': '0',
        'BATTY_TRANSCRIPT_MAINTENANCE': '0', 'BATTY_KILIX_AUTO_RECOVER': '0',
    }
    for key in ('BATTY_CONTROL', 'BATTY_KILIX_RECOVERY_DIR'):
        env.pop(key, None)
    with (private / 'frontend.log').open('w+') as log:
        process = subprocess.Popen([str(ROOT / 'batty'), '--workspace', '--ephemeral',
                                    '--width', '800', '--height', '500', '--', '/bin/cat'],
                                   env=env, cwd=ROOT, stdout=log, stderr=log, start_new_session=True)
        try:
            endpoint = str(wait_for(lambda: next((private / 'registry').glob('*/control.sock'), None)))
            first = request(endpoint, 'list')['panes'][0]['id']
            right = request(endpoint, 'launch', first, b'\x01/bin/cat\0')['id']
            page = request(endpoint, 'launch', 0, b'\x01/bin/cat\0')['id']
            panes = {p['id']: p for p in request(endpoint, 'list')['panes']}
            assert len(panes) == 3 and panes[first]['tab'] == panes[right]['tab']
            assert panes[page]['tab'] != panes[first]['tab'] and panes[page]['active']
            request(endpoint, 'focus', right)
            assert request(endpoint, 'info', right)['panes'][0]['active']
            request(endpoint, 'paste', right, 'workspace Ω 中\n'.encode())
            wait_for(lambda: 'workspace Ω 中' in request(endpoint, 'dump', right))
            assert 'workspace Ω 中' not in request(endpoint, 'dump', first)
            # Resize/fullscreen requests are scoped to this test's surface. The
            # compositor decides the final dimensions (e.g. a kiosk shell).
            for operation, width, height in ((5, 900, 600), (1, 0, 0), (2, 0, 0)):
                request(endpoint, 'os-window', payload=struct.pack('<BII', operation, width, height))
                request(endpoint, 'ping')
            timings = []
            for i in range(20):
                token = f'ROUNDTRIP-{i:03d}'
                start = time.monotonic()
                request(endpoint, 'send', right, (token + '\n').encode())
                wait_for(lambda: token in request(endpoint, 'dump', right))
                timings.append((time.monotonic() - start) * 1000)
            request(endpoint, 'close', page)
            request(endpoint, 'close', right)
            assert [p['id'] for p in request(endpoint, 'list')['panes']] == [first]
            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=5) == 143
            print(json.dumps({'passed': True, 'requested_video_driver': env.get('SDL_VIDEODRIVER'),
                              'roundtrip_samples': len(timings),
                              'control_to_pty_dump_ms_median': round(statistics.median(timings), 3),
                              'control_to_pty_dump_ms_max': round(max(timings), 3),
                              'note': 'Control/PTY observation latency; not physical input-to-display latency.'}))
        except BaseException:
            log.flush(); log.seek(0); print(log.read(), file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
