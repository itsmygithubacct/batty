#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Advertised remote PIDs never confer local process ownership."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import control_paths
import kilix_overlay
import kilix_panes
import kilix_remote
from local_process import pane_process, process_info, process_owner


def check_remote(pane, endpoint):
    """Use a real mirror endpoint, with a PID colliding with this caller."""
    pane = pane | {'id': 1, 'tab': 1, 'window': 1, 'active': True,
                   'observe': False, 'exit_status': None, 'title': 'remote',
                   'pid': os.getpid(), '_endpoint': endpoint}
    assert process_owner(pane) == 0
    assert pane_process(pane) is None
    try:
        kilix_remote.self_pane([pane])
    except ValueError:
        pass
    else:
        raise AssertionError('Remote PID identified as calling pane')
    try:
        kilix_remote.current_directory(pane)
    except ValueError:
        pass
    else:
        raise AssertionError('Remote PID exposed local cwd')
    process, cwd, foreground = kilix_panes.process_info(pane)
    assert process['name'] is None and not process['argv'] and not process['foreground']
    assert cwd is None and foreground == []

    def reply(*args, **kwargs):
        return {'panes': [dict(pane)]}

    with patch('control.request', side_effect=reply), \
            patch.dict(os.environ, {'BATTY_CONTROL_DIR': str(Path(endpoint).parent.parent),
                                    'BATTY_CONTROL': endpoint}):
        try:
            control_paths.resolve_endpoint()
        except ValueError as error:
            assert 'controlling pane' in str(error), error
        else:
            raise AssertionError('Remote PID selected as controlling endpoint')
        assert control_paths.resolve_endpoint(endpoint) == endpoint
    with patch.object(kilix_panes, 'request', side_effect=reply):
        snapshot = kilix_panes.pane_snapshot(endpoint)
    assert snapshot['self_pane_id'] is None
    record = snapshot['panes'][0]
    assert record['coding_session'] is None and record['cwd'] is None
    assert record['activity'] == 'unknown'
    with patch.object(kilix_overlay, 'request', side_effect=reply) as request:
        kilix_overlay.sample(endpoint, [1])
    assert request.call_args.args == (endpoint, 'telemetry', 1, b'unknown\0\0\0')


def main():
    with tempfile.TemporaryDirectory(prefix='bt-process-') as directory:
        root = Path(directory)
        front = root / 'front-12345678'
        front.mkdir(mode=0o700)
        endpoint = str(front / 'control.sock')
        # A Python stream mirror has this same peer identity, despite advertising
        # a remote child PID. Exercise real SO_PEERCRED, not a mocked owner check.
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(endpoint)
            os.chmod(endpoint, 0o600)
            listener.listen(64)
            listener.settimeout(.1)
            done = threading.Event()
            def drain():
                while not done.is_set():
                    try:
                        connection, _ = listener.accept()
                        connection.close()
                    except socket.timeout:
                        pass
            thread = threading.Thread(target=drain)
            thread.start()
            try:
                check_remote({'persistent': True, 'session_dir': str(front),
                              'session': 'control'}, endpoint)
                with subprocess.Popen(['/bin/sleep', '30']) as child:
                    try:
                        pane = {'persistent': False, 'pid': child.pid,
                                'exit_status': None, '_endpoint': endpoint}
                        assert pane_process(pane) is not None
                        assert process_info(child.pid, process_owner(pane))['cwd'] == os.getcwd()
                        info, cwd, records = kilix_panes.process_info(pane)
                        assert info['name'] == 'sleep' and cwd == os.getcwd() and records
                        assert kilix_remote.current_directory(pane) == os.getcwd()
                        assert pane_process(pane | {'pid': 1}) is None
                        assert pane_process(pane | {'exit_status': 0}) is None
                        assert pane_process({'pid': child.pid}) is None
                    finally:
                        child.terminate()
            finally:
                done.set()
                thread.join()
    print('PASS local process ownership: colliding remote PID, discovery, cwd, snapshot, overlay and local child')


if __name__ == '__main__':
    main()
