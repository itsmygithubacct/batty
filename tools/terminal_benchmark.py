#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Completion-fenced terminal workloads; run in a disposable terminal, not a user shell.

DSR replies measure PTY/terminal-parser completion, NOT rendering/presentation.
The same fixed bytes are sent independently of terminal size (minimum 80x24).
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import select
import termios
import time
import tty


def write_all(data):
    view = memoryview(data)
    while view:
        sent = os.write(1, view)
        if not sent:
            raise RuntimeError('Terminal output stopped')
        view = view[sent:]


def fence():
    write_all(b'\x1b[6n')
    received = bytearray()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if select.select([0], [], [], max(0, deadline - time.monotonic()))[0]:
            chunk = os.read(0, 256)
            if not chunk:
                raise RuntimeError('Terminal input closed')
            received.extend(chunk)
            if re.search(rb'\x1b\[[0-9]+;[0-9]+R', received):
                return
    raise TimeoutError('Terminal DSR completion deadline')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--lines', type=int, default=20000)
    parser.add_argument('--frames', type=int, default=90)
    args = parser.parse_args()
    if not 1 <= args.lines <= 1000000 or not 1 <= args.frames <= 10000:
        parser.error('workload size out of bounds')
    size = os.get_terminal_size()
    if size.columns < 80 or size.lines < 24:
        parser.error('workload requires at least 80 columns and 24 rows')
    old = termios.tcgetattr(0)
    output = {'schema': 1, 'terminal_size': list(size), 'samples': [],
              'measurement': 'DSR-fenced PTY/parser completion; not physical input/display latency'}
    scroll = (b'\x1b[38;2;30;160;220m' + b'0123456789abcdef' * 4 + b'\x1b[0m\r\n') * args.lines
    frame = b'\x1b[H' + b''.join(b'\x1b[%d;1H\x1b[48;2;%d;40;100m' % (row, row * 7) + b' ' * 78 for row in range(1, 24))
    try:
        tty.setraw(0)
        write_all(b'\x1b[?1049h\x1b[?25l\x1b[2J')
        fence()
        start = time.monotonic()
        write_all(scroll)
        fence()
        output['samples'].append({'workload': 'scroll', 'bytes': len(scroll),
                                  'sha256': hashlib.sha256(scroll).hexdigest(),
                                  'seconds': time.monotonic() - start})
        elapsed = []
        start = time.monotonic()
        for number in range(args.frames):
            target = start + number / 30
            if target > time.monotonic():
                time.sleep(target - time.monotonic())
            sent = time.monotonic()
            write_all(frame)
            fence()
            elapsed.append((time.monotonic() - sent) * 1000)
        output['samples'].append({'workload': 'paced-redraw', 'bytes_per_frame': len(frame),
                                  'sha256': hashlib.sha256(frame).hexdigest(),
                                  'requested_fps': 30, 'frames': args.frames,
                                  'seconds': time.monotonic() - start, 'completion_ms': elapsed})
        output['passed'] = True
    finally:
        try:
            write_all(b'\x1b[0m\x1b[?25h\x1b[?1049l')
        finally:
            termios.tcsetattr(0, termios.TCSANOW, old)
    temporary = args.output.with_suffix('.tmp')
    temporary.write_text(json.dumps(output, indent=2) + '\n')
    temporary.replace(args.output)


if __name__ == '__main__':
    main()
