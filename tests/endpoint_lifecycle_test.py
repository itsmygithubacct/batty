#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Conservative registry reaping and directory-FD Unix socket addressing."""
from concurrent.futures import ThreadPoolExecutor
import errno
import fcntl
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
from control_paths import frontend_candidates, prune_frontend
from unix_socket import address
from kilix_stream_mirror import StreamMirror

with tempfile.TemporaryDirectory(prefix='bt-endpoints-') as temporary:
    root = Path(temporary) / ('long-' * 35)
    root.mkdir(mode=0o700)
    # A reaped child is a positive, real ESRCH case, not an invented PID.
    child = subprocess.Popen(['/bin/true'])
    child.wait()
    def entry(index, pid=child.pid):
        path = root / f'front-{index:08d}'
        path.mkdir(mode=0o700)
        marker = path / 'frontend.pid'
        marker.write_text(f'{pid}\n')
        marker.chmod(0o600)
        return path
    def listener(path, listen=True):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with address(path / 'control.sock') as target:
            sock.bind(target)
        (path / 'control.sock').chmod(0o600)
        if listen:
            sock.listen(8)
        return sock

    live = entry(0, os.getpid())
    starting = entry(1, os.getpid())
    legacy = entry(2)
    (legacy / 'frontend.pid').unlink()
    unknown = entry(3)
    (unknown / 'user-data').write_text('preserve')
    obsolete_marker = entry(4)
    active = listener(obsolete_marker)
    stale = entry(5)
    listener(stale, False).close()
    locked = entry(6)
    lock = os.open(locked / 'frontend.pid', os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_SH)
    for i in range(7, 150):
        entry(i)
    # Concurrent reapers must not fail or remove a live/initializing endpoint.
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: frontend_candidates(root), range(4)))
    assert {p.name for p in root.iterdir()} == {p.name for p in (live, starting, legacy, unknown, obsolete_marker, locked)}
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
        with address(obsolete_marker / 'control.sock') as target:
            peer.connect(target)
    active.close()
    prune_frontend(obsolete_marker)
    assert not obsolete_marker.exists()
    os.close(lock)
    prune_frontend(locked)
    assert not locked.exists()
    # Permission errors and transient resource failures do not prove death.
    uncertain = entry(150)
    with patch('control_paths.os.kill', side_effect=PermissionError()):
        prune_frontend(uncertain)
    assert uncertain.exists()
    # A directory replaced between the liveness probe and deletion survives.
    raced = entry(151)
    moved = root / 'preserved-old-directory'
    def replace_directory(pid, signal):
        raced.rename(moved)
        raced.mkdir(mode=0o700)
        raise ProcessLookupError()
    with patch('control_paths.os.kill', side_effect=replace_directory):
        prune_frontend(raced)
    assert raced.exists() and (moved / 'frontend.pid').exists()
    # A socket replaced during the failed-connect probe also survives.
    replaced = entry(152)
    listener(replaced, False).close()
    replacement = []
    def replace_socket(*args):
        (replaced / 'control.sock').unlink()
        replacement.append(listener(replaced))
        raise ConnectionRefusedError(errno.ECONNREFUSED, 'test replacement race')
    with patch('socket.socket.connect', side_effect=replace_socket):
        prune_frontend(replaced)
    assert (replaced / 'control.sock').exists()
    replacement[0].close()
    # Refuse symlink parents even for a short socket pathname.
    alias = Path(temporary) / 'alias'
    alias.symlink_to(root, target_is_directory=True)
    try:
        with address(alias / 'control.sock'):
            raise AssertionError('symlink parent accepted')
    except OSError:
        pass
    # Both mirror listeners bind beyond sun_path; construction needs no server.
    mirror = StreamMirror('127.0.0.1', 1, b'x' * 16, str(root), 'mirror')
    try:
        for endpoint in (mirror.endpoint, mirror.control_endpoint):
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                with address(endpoint) as target:
                    peer.connect(target)
    finally:
        mirror.close()
    # The budget still bounds retained entries and never authorizes deletion.
    for i in range(200, 330):
        entry(i, os.getpid())
    try:
        frontend_candidates(root)
    except ValueError as error:
        assert '128-entry' in str(error)
    else:
        raise AssertionError('Discovery budget was not enforced')
    assert all((root / f'front-{i:08d}').exists() for i in range(200, 330))
print('endpoint lifecycle: passed')
