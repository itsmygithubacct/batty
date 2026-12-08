#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Verified local process ownership shared by pane discovery and telemetry."""
import os
from pathlib import Path
import socket
import struct
from unix_socket import address as socket_address


def process_stat(pid):
    root = Path('/proc') / str(pid)
    if root.stat().st_uid != os.geteuid():
        raise ValueError('Process belongs to a different user')
    fields = (root / 'stat').read_text().rsplit(')', 1)[1].split()
    if fields[0] == 'Z':
        raise ValueError('Process has exited')
    return int(fields[1]), int(fields[5]), int(fields[19])


def process_info(pid, owner=0):
    """Read live process details, never the adapter's own environment."""
    result = {'pid': pid, 'cwd': '', 'cmdline': [], 'env': {}}
    if pid <= 0 or owner <= 0:
        return result
    root = Path('/proc') / str(pid)
    try:
        before = verified_process(pid, owner)
        if before is None:
            return result
        result['cwd'] = os.readlink(root / 'cwd')
        result['cmdline'] = [os.fsdecode(x) for x in (root / 'cmdline').read_bytes().split(b'\0') if x]
        result['env'] = dict(os.fsdecode(x).split('=', 1) for x in
                             (root / 'environ').read_bytes().split(b'\0') if b'=' in x)
        if process_stat(pid) != before:
            raise ValueError('Process identity changed during inspection')
    except (OSError, ValueError, IndexError):
        return {'pid': pid, 'cwd': '', 'cmdline': [], 'env': {}}
    return result


def process_owner(pane):
    # A mirror can advertise a PID on another host. Only inspect /proc after
    # proving that the process descends from this local session's actual owner.
    try:
        if pane['persistent']:
            from kilix_frame_source import _connect_owner
            connection = _connect_owner(pane['session_dir'], pane['session'])
        else:
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            connection.settimeout(.3)
            try:
                with socket_address(pane['_endpoint']) as address:
                    connection.connect(address)
            except BaseException:
                connection.close()
                raise
        with connection:
            pid, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if pane['persistent']:
                executable = os.readlink(f'/proc/{pid}/exe').removesuffix(' (deleted)')
                if Path(executable).name != 'batty-state':
                    return 0  # A stream mirror's child PID belongs to its upstream host.
            return pid if uid == os.geteuid() else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def verified_process(pid, owner):
    """Return a live identity only for a process descended from the local peer."""
    if not isinstance(pid, int) or pid <= 0 or owner <= 0:
        return None
    try:
        before = process_stat(pid)
        ancestor = pid
        for _ in range(64):
            if ancestor == owner:
                return before if process_stat(pid) == before else None
            ancestor = process_stat(ancestor)[0]
            if ancestor <= 1:
                break
    except (OSError, ValueError, IndexError):
        pass
    return None


def pane_process(pane, endpoint=None):
    """Verify advertised PID ownership before using it as a local identity."""
    if pane.get('exit_status') is not None:
        return None
    if endpoint is not None:
        pane = pane | {'_endpoint': endpoint}
    return verified_process(pane.get('pid'), process_owner(pane))

