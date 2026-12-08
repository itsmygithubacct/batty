#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Browse styled terminal or command output using a configurable pager."""
import argparse
import os
import io
import sys

from control import request
from control_paths import resolve_endpoint
from kilix_input_source import TEXT_PAGER
from kitty_compat import Workspace
from local_process import process_owner
from scrollback_pager import pane_cwd, snapshot_pager


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket')
    parser.add_argument('--pane', type=int)
    parser.add_argument('--extent', default='all', choices=('all', 'screen', 'selection', 'alternate',
                        'alternate_scrollback', 'last_cmd_output', 'last_non_empty_output',
                        'first_cmd_output_on_screen', 'last_visited_cmd_output'))
    parser.add_argument('--pager')
    parser.add_argument('--search', default='')
    parser.add_argument('--plain', action='store_true')
    parser.add_argument('--print', dest='print_text', action='store_true')
    args = parser.parse_args()
    endpoint = args.socket
    if not endpoint and not (os.environ.get('BATTY_CONTROL') or os.environ.get('BATTY_CONTROL_DIR')):
        endpoint = os.environ.get('KITTY_LISTEN_ON')
    if endpoint == 'batty':
        endpoint = None
    if endpoint:
        endpoint = endpoint.removeprefix('unix:')
        if not os.path.isabs(endpoint):
            raise ValueError('--socket requires a local absolute Batty endpoint')
    workspace = Workspace(resolve_endpoint(endpoint))
    args.match = f'id:{args.pane}' if args.pane is not None else None
    pane, = workspace.targets(args)
    flags = {'all': 0, 'selection': 1, 'screen': 2, 'alternate': 34, 'alternate_scrollback': 32,
             'last_cmd_output': 64, 'first_cmd_output_on_screen': 65,
             'last_visited_cmd_output': 66, 'last_non_empty_output': 67}[args.extent]
    flags |= 0 if args.plain else 4
    printing = args.print_text or (not sys.stdout.isatty() and not args.pager)
    # Preserve get-text's unwrapped output for printing. Pager positions refer
    # to physical terminal rows, including soft wraps.
    flags |= 16 if printing else TEXT_PAGER
    text = request(pane['_endpoint'], 'dump', pane['id'], bytes([flags]))
    if printing:
        sys.stdout.buffer.write(text.encode())
        return 0
    cwd = pane_cwd(pane['pid'], process_owner(pane)) if pane['exit_status'] is None else None
    return snapshot_pager(io.BytesIO(text.encode()), command=args.pager, query=args.search, cwd=cwd)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(f'Kilix scrollback: {error}', file=sys.stderr)
        raise SystemExit(1)
