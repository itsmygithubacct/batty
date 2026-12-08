#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run the configured scrollback pager with an immutable stdin snapshot."""
import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

from local_process import process_stat, verified_process


def pager(data, *, command=None, query='', input_line=1, cursor_line=0, cursor_column=0, secure=False, cwd=None):
    """No shell evaluation: configuration is an argv, as in Kitty."""
    configured = command or os.environ.get('BATTY_SCROLLBACK_PAGER') or 'less --chop-long-lines --RAW-CONTROL-CHARS +INPUT_LINE_NUMBER'
    argv = shlex.split(configured)
    if not argv:
        raise ValueError('Scrollback pager command is empty')
    replacements = {'INPUT_LINE_NUMBER': str(input_line), 'CURSOR_LINE': str(cursor_line),
                    'CURSOR_COLUMN': str(cursor_column), 'SEARCH_QUERY': query}
    argv = [replace_arguments(arg, replacements) for arg in argv]
    env = dict(os.environ, BATTY_SEARCH_QUERY=query)
    if secure:
        env.update(LESS='', LESSOPEN='', LESSCLOSE='', LESSSECURE='1', LESSHISTFILE='/dev/null')
    if not os.path.isabs(argv[0]) and shutil.which(argv[0]) is None:
        print(f'Batty pager: {argv[0]} not found; falling back to less', file=sys.stderr)
        argv[0] = shutil.which('less') or 'less'
    if Path(argv[0]).name == 'less':
        argv.append('-+F')
        if query:
            argv.extend(['-p', query])
    data.seek(0)
    return subprocess.call(argv, stdin=data, env=env, cwd=cwd)


def replace_arguments(arg, replacements):
    for key, value in replacements.items():
        arg = arg.replace(key, value)
    return arg


def pane_cwd(child, owner, state_peer=False):
    try:
        if owner <= 0:
            return None
        if state_peer:
            executable = os.readlink(f'/proc/{owner}/exe').removesuffix(' (deleted)')
            if Path(executable).name != 'batty-state':
                return None
        identity = verified_process(child, owner)
        if identity is None:
            return None
        # Kilix selects the newest member of the foreground process group.
        # Validate membership in this PTY session and the local owner tree.
        group = identity[1]
        candidates = []
        if group > 0:
            for name in os.listdir('/proc'):
                if name.isdigit():
                    pid = int(name)
                    try:
                        if os.getpgid(pid) == group:
                            candidates.append(pid)
                    except OSError:
                        continue
        for pid in [*sorted(candidates, reverse=True), child]:
            try:
                before = verified_process(pid, owner)
                if before is None or os.getsid(pid) != child:
                    continue
                directory = os.readlink(f'/proc/{pid}/cwd')
                if process_stat(pid) == before and process_stat(child) == identity and os.path.isdir(directory):
                    return directory
            except (OSError, ValueError, IndexError):
                continue
    except (OSError, ValueError, IndexError):
        pass
    return None


def snapshot_pager(snapshot, *, command, query, cwd):
    line = snapshot.readline(80)
    header = line.split()
    if not line.endswith(b'\n') or len(header) != 4 or header[0] != b'BTP1' or not all(x.isdigit() for x in header[1:]):
        raise ValueError('Invalid pager snapshot header')
    top, row, column = map(int, header[1:])
    with tempfile.TemporaryFile() as body:
        shutil.copyfileobj(snapshot, body)
        return pager(body, command=command, query=query, input_line=top, cursor_line=row,
                     cursor_column=column, cwd=cwd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', required=True)
    parser.add_argument('--query', default='')
    parser.add_argument('--pager')
    parser.add_argument('--child', type=int, default=0)
    parser.add_argument('--owner', type=int)
    parser.add_argument('--state-peer', action='store_true')
    args = parser.parse_args()
    with open(args.file, 'rb') as data:
        if args.owner is None:
            return pager(data, command=args.pager, query=args.query)
        return snapshot_pager(data, command=args.pager, query=args.query,
                              cwd=pane_cwd(args.child, args.owner, args.state_peer))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(f'Batty pager: {error}', file=sys.stderr)
        raise SystemExit(1)
