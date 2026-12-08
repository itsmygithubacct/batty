#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Private frontend registry and persistent-child endpoint discovery."""
from concurrent.futures import ThreadPoolExecutor
import errno
import fcntl
import socket
import os
from pathlib import Path
import re
import stat
import sys

from local_process import pane_process


def ancestors():
    pid, seen = os.getpid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        yield pid
        try:
            fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
            pid = int(fields[1])
        except (OSError, ValueError, IndexError):
            break


def session_root():
    """Match the native Bash builtin's default persistent-session root."""
    value = os.environ.get('BATTY_SESSION_DIR')
    if value:
        return Path(value)
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    return Path(runtime) / 'batty' if runtime else Path(f'/tmp/batty-{os.geteuid()}')


def private(path, directory):
    value = path.lstat()
    kind = stat.S_ISDIR(value.st_mode) if directory else stat.S_ISSOCK(value.st_mode)
    if not kind or value.st_uid != os.geteuid() or value.st_mode & 0o077:
        raise ValueError(f'Control registry path must be private and owned by this user: {path}')


def registry(create=False):
    configured = os.environ.get('BATTY_CONTROL_DIR')
    if configured:
        root = Path(configured)
    elif os.environ.get('XDG_RUNTIME_DIR'):
        root = Path(os.environ['XDG_RUNTIME_DIR']) / 'batty-control'
    else:
        root = Path(f'/tmp/batty-control-{os.geteuid()}')
    if not root.is_absolute():
        raise ValueError('Control registry must be an absolute path')
    if create:
        try: root.mkdir(mode=0o700)
        except FileExistsError: pass
    private(root, True)
    return root


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def prune_frontend(path):
    """Reap only marked, dead frontends; uncertainty always preserves data.

    The marker is written before socket creation. A missing socket alone cannot
    distinguish a crashed frontend from one still initializing. PID reuse is
    deliberately conservative. Directory locks serialize concurrent reapers;
    the marker lock excludes native listeners without blocking workspace saves.
    """
    from unix_socket import address
    fd = owner = -1
    try:
        private(path, True)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        snapshot = {name: os.stat(name, dir_fd=fd, follow_symlinks=False)
                    for name in os.listdir(fd)}
        if not snapshot.keys() <= {'frontend.pid', 'compat-group', 'control.sock'}:
            return
        marker = snapshot.get('frontend.pid')
        if marker is None or not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.geteuid() or marker.st_mode & 0o077:
            return
        owner = os.open('frontend.pid', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if identity(os.fstat(owner)) != identity(marker):
            return
        value = os.read(owner, 32)
        if not re.fullmatch(rb'[1-9][0-9]*\n', value):
            return
        pid = int(value)
        try:
            os.kill(pid, 0)
            return
        except ProcessLookupError:
            pass
        # Refuse to remove a live listener, even with an obsolete marker.
        endpoint = snapshot.get('control.sock')
        if endpoint is not None:
            private(path / 'control.sock', False)
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as probe:
                probe.settimeout(0.1)
                try:
                    with address(path / 'control.sock') as target:
                        probe.connect(target)
                    return
                except OSError as error:
                    if error.errno != errno.ECONNREFUSED:
                        return
        for name, info in snapshot.items():
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return
            if name != 'control.sock' and not stat.S_ISREG(info.st_mode):
                return
            if identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != identity(info):
                return
        directory = os.fstat(fd)
        current = path.lstat()
        if (directory.st_dev, directory.st_ino) != (current.st_dev, current.st_ino):
            return
        for name in snapshot:
            os.unlink(name, dir_fd=fd)
        path.rmdir()
    except (OSError, ValueError, OverflowError):
        pass
    finally:
        if owner >= 0:
            os.close(owner)
        if fd >= 0:
            os.close(fd)


def frontend_candidates(root):
    # Scan through stale entries before applying the discovery budget. Never
    # recurse or delete unknown files, legacy directories, or initializing hosts.
    candidates = []
    with os.scandir(root) as entries:
        for entry in entries:
            if not re.fullmatch(r'front-[A-Za-z0-9]{8}', entry.name) or not entry.is_dir(follow_symlinks=False):
                continue
            prune_frontend(Path(entry.path))
            if entry.is_dir(follow_symlinks=False) and Path(entry.path).exists():
                candidates.append(entry)
    if len(candidates) > 128:
        raise ValueError('Control registry exceeds its 128-entry discovery limit; supply --socket PATH')
    return candidates


def frontend_endpoints(root=None):
    """Return live private frontend endpoints with registry-local window IDs."""
    root = registry() if root is None else Path(root)
    private(root, True)
    candidates = frontend_candidates(root)

    def inspect(entry):
        from control import request
        try:
            if not entry.is_dir(follow_symlinks=False) or not re.fullmatch(r'front-[A-Za-z0-9]{8}', entry.name):
                return None
            path = Path(entry.path) / 'control.sock'
            private(path.parent, True)
            private(path, False)
            panes = request(str(path), 'list', timeout=0.3)['panes']
            return entry.name, str(path), panes
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        return sorted((item for item in pool.map(inspect, candidates) if item), key=lambda item: item[0])


def resolve_window(identity):
    if not re.fullmatch(r'front-[A-Za-z0-9]{8}', identity):
        raise ValueError('Window ID must come from kilix ls --all')
    matches = [path for name, path, _ in frontend_endpoints() if name == identity]
    if len(matches) != 1:
        raise ValueError(f'No live Kilix window matches {identity}')
    return matches[0]


def resolve_endpoint(explicit=None):
    """Explicit endpoints bypass discovery; defaults must follow the caller.

    Without a registry environment (custom hosts/older sessions), preserve the
    BATTY_CONTROL contract. With a registry, require a live non-observer view
    whose PTY process is an ancestor, never another pane merely sharing a host.
    """
    if explicit:
        return explicit
    preferred = os.environ.get('BATTY_CONTROL')
    if not os.environ.get('BATTY_CONTROL_DIR'):
        if not preferred:
            raise ValueError('Set BATTY_CONTROL or supply --socket PATH')
        return preferred
    root = registry()
    lineage = set(ancestors())

    def owns(path):
        from control import request
        try:
            private(path.parent, True)
            private(path, False)
            panes = request(str(path), 'list', timeout=0.3)['panes']
            return any(p['pid'] in lineage and p['exit_status'] is None and not p['observe']
                       and pane_process(p, str(path)) is not None for p in panes)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return False

    if preferred and owns(Path(preferred)):
        return preferred
    candidates = frontend_candidates(root)
    paths = [Path(entry.path) / 'control.sock' for entry in candidates
             if entry.name.startswith('front-') and entry.is_dir(follow_symlinks=False)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        matches = [str(path) for path, matched in zip(paths, pool.map(owns, paths)) if matched]
    if len(matches) != 1:
        raise ValueError('Cannot find one attached controlling pane for this process; supply --socket PATH')
    return matches[0]


if __name__ == '__main__':
    try:
        print(registry(create=True))
    except (OSError, ValueError) as error:
        print(f'Batty: {error}', file=sys.stderr)
        sys.exit(1)
