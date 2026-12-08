#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""A surviving SDK client reports its native context before and after reattach."""
import json
import os
from pathlib import Path
import sys
import time

from kilix_sdk import geometry

path = Path(sys.argv[1])
counter = 0
while True:
    deadline = time.monotonic() + 5
    while True:
        try:
            raw, placement = geometry.current(timeout=2)
            break
        except Exception:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.03)
    value = {'counter': counter, 'pid': os.getpid(), 'geometry': raw,
             'pane': int(os.environ['KITTY_WINDOW_ID']), 'host': int(os.environ['KITTY_PID']),
             'control': os.environ['BATTY_CONTROL']}
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value))
    temporary.replace(path)
    if not sys.stdin.readline():
        break
    counter += 1
