#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import json
import os
import sys
import termios
import tty

text = sys.stdin.buffer.read()
assert b'\x1b[' in text, 'styled snapshot'
assert os.environ['BATTY_SEARCH_QUERY'] == '--help', 'literal option-shaped search query'
with open(os.environ['BATTY_TEST_PAGER_REPORT'], 'w') as report:
    json.dump({'text': text.decode(), 'query': os.environ.get('BATTY_SEARCH_QUERY')}, report)
with open('/dev/tty', 'rb+', buffering=0) as terminal:
    old = termios.tcgetattr(terminal)
    try:
        tty.setraw(terminal)
        terminal.write(b'PAGER_READY')
        assert terminal.read(1) == b'q'
    finally:
        termios.tcsetattr(terminal, termios.TCSANOW, old)
