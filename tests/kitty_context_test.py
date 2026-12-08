#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Refresh SDK pane IDs and screen geometry after the frontend dies."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import request
from kilix_frame_source import FrameSource


def until(function, process=None):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        assert process is None or process.poll() is None, 'SDK frontend exited'
        time.sleep(.03)
    raise AssertionError('SDK context deadline')


with tempfile.TemporaryDirectory(prefix='bt-sdk-context-') as directory:
    private = Path(directory)
    ready, report = private / 'ready', private / 'report.json'
    owners = os.environ['BATTY_TEST_SESSION_DIR']
    env = os.environ | {'BATTY_CONTROL_DIR': str(private / 'registry'),
                        'BATTY_KILIX_CONFIG': str(ROOT / 'tests/window_launch_config.bash'),
                        'BATTY_WINDOW_LAUNCH_READY': str(ready), 'BATTY_KILIX_SKIP_INITIAL_RECOVERY': '1',
                        'BATTY_TRANSCRIPT_ENABLED': '0', 'BATTY_SESSION_DIR': owners,
                        'PYTHONPATH': str(ROOT / 'third_party/kilix-desktop/src/config')}
    for name in ('BATTY_COMPAT_GROUP', 'BATTY_CONTROL', 'KITTY_WINDOW_ID', 'KITTY_PID'):
        env.pop(name, None)
    processes = []
    with (private / 'frontends.log').open('w+') as log:
        try:
            original = subprocess.Popen([str(ROOT / 'kilix'), '--session', 'sdk-context', '--',
                                         sys.executable, str(ROOT / 'tests/kitty_context_client.py'), str(report)],
                                        env=env, stdout=log, stderr=log)
            processes.append(original)
            until(lambda: ready.exists() and report.exists(), original)
            first_endpoint, first_pane = ready.read_text().split()
            first = json.loads(report.read_text())
            assert first['pane'] == int(first_pane) and first['host'] == original.pid
            assert first['control'] == first_endpoint and first['geometry']['pane_id'] == first['pane']
            original.kill()
            original.wait(timeout=5)
            # Observe the retained owner after the dead controller's socket is
            # drained, so the next attach does not race its exclusive lease.
            def detached():
                with FrameSource(owners, 'sdk-context') as source:
                    return source.latest_words[19] == 0
            until(detached)
            ready.unlink()
            replacement = subprocess.Popen([str(ROOT / 'kilix'), '--attach', 'sdk-context'],
                                           env=env, stdout=log, stderr=log)
            processes.append(replacement)
            until(ready.exists, replacement)
            endpoint, pane = ready.read_text().split()
            assert endpoint != first_endpoint and int(pane) != first['pane']
            request(endpoint, 'send', int(pane), b'next\n')
            until(lambda: json.loads(report.read_text())['counter'] == 1, replacement)
            second = json.loads(report.read_text())
            assert second['pid'] == first['pid']
            assert second['pane'] == int(pane) and second['host'] == replacement.pid
            assert second['control'] == endpoint and second['geometry']['pane_id'] == int(pane)
            assert second['geometry']['screen_coordinates_supported'] and second['geometry']['visible']
            print('SDK context: surviving PID, refreshed host/pane/endpoint, native geometry after frontend loss')
        except BaseException:
            log.flush()
            log.seek(0)
            print(log.read(), file=sys.stderr)
            raise
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
