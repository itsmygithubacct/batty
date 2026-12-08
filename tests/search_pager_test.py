#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Pager argv/stdin fidelity and replayed raw/archived transcript views."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from scrollback_pager import pager, pane_cwd

if '--private-display' not in sys.argv:
    os.execvp('xvfb-run', ['xvfb-run', '-a', sys.executable, __file__, '--private-display'])

with tempfile.TemporaryDirectory(prefix='bt-search-pager-') as tmp:
    root = Path(tmp)
    fixture = root / 'capture.py'
    fixture.write_text('import json,os,sys\njson.dump({"args":sys.argv[2:],"text":sys.stdin.read(),"query":os.environ["BATTY_SEARCH_QUERY"]},open(sys.argv[1],"w"))\n')
    receipt = root / 'receipt.json'
    command = shlex.join([sys.executable, str(fixture), str(receipt), 'INPUT_LINE_NUMBER',
                          'CURSOR_LINE', 'CURSOR_COLUMN', 'SEARCH_QUERY', ';touch should-not-exist'])
    query = "a'; $(false) .* αβ"
    with tempfile.TemporaryFile() as snapshot:
        snapshot.write(b'\x1b[31mstyled\x1b[0m\n')
        assert pager(snapshot, command=command, query=query, input_line=7, cursor_line=4, cursor_column=2) == 0
    r = json.loads(receipt.read_text())
    assert r['args'] == ['7', '4', '2', query, ';touch should-not-exist'] and r['query'] == query, r
    assert r['text'] == '\x1b[31mstyled\x1b[0m\n'
    assert not (ROOT / 'should-not-exist').exists()
    data = b'\x1b[31mred\x1b[0m\r\nsearchable UTF-8 \xce\xb1\xce\xb2\r\n'
    (root / 'raw.log').write_bytes(data); (root / 'raw.log').chmod(0o600)
    (root / 'archive').mkdir(mode=0o700)
    encoded = subprocess.check_output(['zstd', '-q', '-c'], input=data)
    (root / 'archive/old.log.zst').write_bytes(encoded); (root / 'archive/old.log.zst').chmod(0o600)
    def cli(*args, good=True):
        result = subprocess.run([str(ROOT / 'kilix'), 'transcript', '--directory', str(root), *args], capture_output=True, timeout=10)
        assert (result.returncode == 0) == good, result.stderr
        return result.stdout
    raw, archived = cli('view', 'raw'), cli('view', 'old')
    assert raw == archived and b'searchable' in raw and b'\x1b' not in raw, (raw, archived)
    assert cli('clean', 'old') == raw
    cli('view', 'old', '--pager', command, '--search', query)
    r = json.loads(receipt.read_text())
    assert r['text'].encode() == raw and r['query'] == query
    (root / 'unsafe.log').symlink_to(root / 'raw.log')
    cli('view', 'unsafe', good=False)
    (root / 'archive/broken.log.zst').write_bytes(b'not a zstd frame'); (root / 'archive/broken.log.zst').chmod(0o600)
    assert cli('view', 'broken', good=False) == b''

vendor = ROOT / 'third_party/kilix-transcript-clean'
manifest = json.loads((vendor / 'upstream.json').read_text())
for name, digest in manifest['files'].items():
    assert hashlib.sha256((vendor / name).read_bytes()).hexdigest() == digest, name
print('PASS pager literal argv, styled stdin, query seeding, replayed archived transcript search, unsafe-file rejection and provenance')


def live_pagers():
    """Exercise the native keybinding and public CLI on the same stable PTY."""
    import time
    from control import request

    with tempfile.TemporaryDirectory(prefix='bt-live-pager-') as directory:
        root = Path(directory)
        cwd = root / 'child cwd'
        cwd.mkdir()
        ready, receipt = root / 'ready', root / 'pager.json'
        fixture = root / 'pager.py'
        fixture.write_text(
            'import json,os,sys\nfrom pathlib import Path\n'
            'p=Path(sys.argv[1]); t=p.with_suffix(".tmp")\n'
            't.write_text(json.dumps([os.getcwd(),sys.argv[2:],sys.stdin.read()]))\n'
            't.replace(p)\n')
        command = shlex.join([sys.executable, str(fixture), str(receipt), 'INPUT_LINE_NUMBER',
                              'CURSOR_LINE', 'CURSOR_COLUMN'])
        env = os.environ | {
            'BATTY_SESSION_DIR': str(root / 'owners'), 'BATTY_CONTROL_DIR': str(root / 'registry'),
            'BATTY_KILIX_CONFIG': str(ROOT / 'tests/window_launch_config.bash'),
            'BATTY_WINDOW_LAUNCH_READY': str(ready), 'BATTY_SCROLLBACK_PAGER': command,
            'BATTY_TRANSCRIPT_ENABLED': '0', 'BATTY_TRANSCRIPT_MAINTENANCE': '0',
            'BATTY_KILIX_AUTO_RECOVER': '0', 'BATTY_KILIX_SKIP_INITIAL_RECOVERY': '1',
            'BATTY_KILIX_WINDOW_TITLE': 'Pager fixture', 'BATTY_OFFLINE': '1', 'XDG_STATE_HOME': str(root / 'state'), 'SDL_VIDEODRIVER': 'x11',
            'LIBGL_ALWAYS_SOFTWARE': '1',
        }
        # Use a real session-leader PID that would pass ancestry and cwd checks
        # if a non-state peer were trusted as a local owner.
        with subprocess.Popen(['cat'], start_new_session=True, cwd=cwd, stdin=subprocess.PIPE) as collision:
            try:
                assert pane_cwd(collision.pid, os.getpid()) == str(cwd)
                assert pane_cwd(collision.pid, os.getpid(), state_peer=True) is None
            finally:
                collision.terminate()
        child = ('import os,sys; os.chdir(sys.argv[1]); '
                 'print("\\n".join("row%d"%i for i in range(180))); '
                 'print("\\033]133;C\\aextent marker\\033]133;D;0\\a\\033[3;5H",end="",flush=True); input()')
        for mode in (['--ephemeral'], ['--session', 'pager']):
            # Keep the session leader in the frontend cwd while its foreground job changes cwd.
            with subprocess.Popen([ROOT / 'kilix', *mode, '--', '/bin/bash', '--noprofile', '--norc',
                                   '-imc', '"$@"; exit', 'fixture', sys.executable, '-c', child, cwd],
                                  env=env) as front:
                try:
                    deadline = time.monotonic() + 35
                    while not ready.exists() and front.poll() is None and time.monotonic() < deadline:
                        time.sleep(.04)
                    endpoint, pane = ready.read_text().split()
                    while 'row179' not in request(endpoint, 'dump', int(pane)):
                        assert time.monotonic() < deadline
                        time.sleep(.04)
                    subprocess.run([ROOT / 'kilix', 'scrollback', '--socket', endpoint, '--pane', pane,
                                    '--pager', command], check=True, timeout=8, env=env)
                    actual_cwd, args, text = json.loads(receipt.read_text())
                    top = int(args[0])
                    screen = request(endpoint, 'dump', int(pane), b'\x02')
                    assert screen.splitlines()[0] == f'row{top-1}', (screen, args)
                    assert top > 1 and args[1:] == ['3', '5'] and actual_cwd == str(cwd)
                    assert 'row179' in text and 'BTP1' not in text
                    receipt.unlink()
                    xid = subprocess.check_output(['xdotool', 'search', '--onlyvisible', '--pid',
                                                   str(front.pid)]).splitlines()[0]
                    subprocess.run(['xdotool', 'windowfocus', '--sync', xid], check=True, timeout=5)
                    subprocess.run(['xdotool', 'key', 'ctrl+shift+h'], check=True)
                    while not receipt.exists() and time.monotonic() < deadline:
                        time.sleep(.04)
                    assert json.loads(receipt.read_text()) == [actual_cwd, args, text]
                    # Wait for the short-lived pager overlay to close, then move the owner viewport.
                    initial_screen = screen
                    while screen == initial_screen:
                        assert time.monotonic() < deadline, 'viewport did not scroll'
                        subprocess.run(['xdotool', 'key', 'shift+Page_Up'], check=True)
                        time.sleep(.1)
                        screen = request(endpoint, 'dump', int(pane), b'\x02')
                    subprocess.run([ROOT / 'kilix', 'scrollback', '--socket', endpoint,
                                    '--pager', command], check=True, timeout=8, env=env)
                    scrolled_cwd, scrolled_args, _ = json.loads(receipt.read_text())
                    assert scrolled_cwd == actual_cwd and scrolled_args[1:] == ['0', '0']
                    assert screen.splitlines()[0] == f'row{int(scrolled_args[0])-1}'
                    subprocess.run([ROOT / 'kilix', 'scrollback', '--socket', endpoint,
                                    '--extent', 'last_cmd_output', '--plain', '--pager', command],
                                   check=True, timeout=8, env=env)
                    assert json.loads(receipt.read_text()) == [actual_cwd, ['0', '0', '0'], 'extent marker']
                    print(f'PASS {mode[0]} native and CLI pager cwd, viewport and cursor', flush=True)
                finally:
                    front.terminate()
                    front.wait(timeout=8)
                    if (root / 'owners/pager.sock').exists():
                        subprocess.run([ROOT / 'batty', '--terminate', 'pager', '--session-dir',
                                        root / 'owners'], env=env | {'BATTY_CONFIG': '/dev/null'},
                                       check=True, timeout=12)
            ready.unlink()
            receipt.unlink()


live_pagers()
