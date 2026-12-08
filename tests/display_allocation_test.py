#!/usr/bin/env python3
"""Machine-wide X display leases across independently configured provider roots."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'third_party/kilix-apps/config'))
from stream import StreamSupervisor

if '--child' in sys.argv:
    from kilix_sdk.xapp import XAppSession
    with XAppSession('concurrent', 64, 48) as session:
        sys.stdin.readline()
        session.start_xvfb()
        session.connect()
        session.xd.sync()
        print(json.dumps({'display': session.display}), flush=True)
        sys.stdin.readline()
    sys.exit(0)

with tempfile.TemporaryDirectory(prefix='bt-display-leases-') as directory:
    supervisors = []
    children = []
    try:
        # Reserve before either socket exists: per-root locks deterministically
        # hand out the same number here and cannot protect concurrent startup.
        for label in ('first', 'second'):
            with patch.dict(os.environ, {'KILIX_SESSION_HOME': directory + '/' + label}):
                supervisors.append(StreamSupervisor('lease'))
        first, second = supervisors
        assert first.runtime_root != second.runtime_root
        a = first.pick_display(16000, 16100)
        b = second.pick_display(16000, 16100)
        assert a != b, (a, b)
        class Exited:
            def poll(self): return 1
        with patch('stream.os.path.exists', return_value=True):
            assert not first._wait_x(a, process=Exited()), 'foreign socket accepted'
        safe = Path(directory) / 'unsafe-test'
        safe.mkdir(mode=0o700)
        (safe / 'X17000.lock').symlink_to(Path(directory) / 'victim')
        saved = first.lockdir
        first.lockdir = str(safe)
        try:
            try:
                first.pick_display(17000, 17001)
            except OSError:
                pass
            else:
                raise AssertionError('symlink lease accepted')
            assert not (Path(directory) / 'victim').exists()
        finally:
            first.lockdir = saved
        # Simultaneous actual authenticated connections, using distinct roots.
        for label in ('one', 'two'):
            env = dict(os.environ, KILIX_SESSION_HOME=directory + '/' + label,
                       KILIX_STORAGE_HOME=directory + '/' + label)
            children.append(subprocess.Popen([sys.executable, '-B', __file__, '--child'],
                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True))
        for child in children:
            child.stdin.write('start\n'); child.stdin.flush()
        displays = []
        for child in children:
            assert select.select([child.stdout], [], [], 20)[0], 'X startup deadline'
            line = child.stdout.readline()
            if not line:
                raise AssertionError(child.stderr.read())
            displays.append(json.loads(line)['display'])
        assert len(set(displays)) == 2, displays
        for child in children:
            out, err = child.communicate('stop\n', timeout=15)
            assert child.returncode == 0, (out, err)
        print('PASS shared display reservation, foreign-child rejection, symlink refusal and concurrent authenticated X11')
    finally:
        for child in children:
            if child.poll() is None:
                child.kill(); child.communicate(timeout=10)
        for supervisor in supervisors:
            supervisor.cleanup()
