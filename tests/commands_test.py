#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Exercise standalone commands without a frontend or installed Kilix state."""
import hashlib
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import tempfile
import termios
import time

ROOT = Path(__file__).resolve().parent.parent
PROVIDER = ROOT / 'third_party/kilix-commands'
manifest = json.loads((PROVIDER / 'upstream.json').read_text())
for name, digest in manifest['files'].items():
    expected = manifest.get('adapted_files', {}).get(name, digest)
    assert hashlib.sha256((PROVIDER / name).read_bytes()).hexdigest() == expected, name

with tempfile.TemporaryDirectory(prefix='bt-commands-') as temporary:
    base = Path(temporary)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('BATTY_', 'KILIX_', 'KITTY_'))}
    env.update(HOME=str(base), XDG_STATE_HOME=str(base / 'state'),
               XDG_DATA_HOME=str(base / 'data'), BATTY_OFFLINE='1', BUILD_JOBS='2',
               KILIX_STORAGE_HOME=str(base / 'foreign'), TMUX='foreign,1,0')

    def run(*args, code=0):
        done = subprocess.run([str(ROOT / 'kilix'), *args], env=env,
                              capture_output=True, text=True, timeout=15)
        assert done.returncode == code, (args, done.returncode, done.stdout, done.stderr)
        return done.stdout

    for command in ('video', 'ralph', 'tmux', 'models', 'wizard'):
        assert 'usage:' in run(command, '--help')
    for command in ('skills', 'agent-control', 'agent', 'action', 'session', 'desktop-action'):
        assert 'usage:' in run(command, '--help')
    for option in ('--force-install', '--with-tb', '--without-tb'):
        run('tmux', option, code=1)
    assert not (base / 'state').exists(), 'help must not initialize state'
    run('video', '--install-player', code=1)
    run('video', '--install-player', '--help')
    assert not (base / 'data').exists(), 'offline install must not initialize storage'

    # The default server and inherited TMUX must never select the target.
    error = json.loads(run('tmux', '--json', 'list', code=2))
    assert error['code'] == 'EUSAGE'
    socket = base / 'tmux.sock'
    control = ('tmux', '--socket', str(socket), '--json')
    try:
        json.loads(run(*control, 'new', 'exact', '--cwd', str(base)))
        state = json.loads(run(*control, 'list'))
        assert state['ok'], state
        run(*control, 'send', 'ex', 'wrong', code=3)
        # Literal input is buffered; a separate key submits it. Semicolon and
        # quotes must survive tmux command parsing, and no phantom Enter occurs.
        marker = base / 'submitted'
        command = "printf '%s' 'literal ; $HOME \"quotes\"' > " + str(marker)
        run(*control, 'send', 'exact', command)
        time.sleep(.1)
        assert not marker.exists()
        run(*control, 'key', 'exact', 'Enter')
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert marker.read_text() == 'literal ; $HOME "quotes"'
        run(*control, 'rename', 'exact', 'renamed')
        run(*control, 'read', 'renamed', '--lines', '20')
        run(*control, 'close', 'renamed')
    finally:
        subprocess.run(['tmux', '-S', str(socket), 'kill-server'],
                       capture_output=True, timeout=5)

    # Durable mailboxes: duplicate enqueue is idempotent, receive requires the
    # receiver's idle assertion, acknowledgment and completion remain separate.
    run('ralph', 'target', 'add', '--target', 'test-conversation', '--mailbox')
    command = ('ralph', 'enqueue', '--target', 'test-conversation', '--text',
               'literal Unicode 雪', '--message-id', 'test-message')
    first = json.loads(run(*command))
    assert json.loads(run(*command)) == first
    run('ralph', 'receive', '--target', 'test-conversation', code=2)
    received = json.loads(run('ralph', 'receive', '--target', 'test-conversation', '--idle'))
    assert received['message']['id'] == 'test-message', received
    run('ralph', 'ack', 'test-message', '--target', 'test-conversation')
    run('ralph', 'complete', 'test-message', '--target', 'test-conversation')
    assert json.loads(run('ralph', 'queue')) == []
    assert (base / 'state/batty/ralph').is_dir()
    assert not (base / 'state/kilix').exists()
    assert not (base / 'foreign').exists()

    # A real PTY and a controlled player verify literal argv, private selection,
    # nonzero exit propagation and terminal-mode restoration after player failure.
    player = base / 'data/batty/kilix/media/mpv-0.40.0-kilix1/bin/mpv'
    player.parent.mkdir(parents=True)
    record = base / 'player.json'
    player.write_text('#!/usr/bin/python3\nimport json,sys,termios\n'
                      + 'from pathlib import Path\n'
                      + 'Path(' + repr(str(record)) + ').write_text(json.dumps(sys.argv[1:]))\n'
                      + 'state=termios.tcgetattr(0); state[3] &= ~termios.ECHO; termios.tcsetattr(0,termios.TCSANOW,state)\n'
                      + 'sys.exit(7)\n')
    player.chmod(0o700)
    binaries = base / 'bin'
    binaries.mkdir()
    for name in ('dirname', 'readlink', 'python3'):
        (binaries / name).symlink_to('/usr/bin/' + name)
    env['PATH'] = str(binaries)
    run('video', 'sample.mp4', code=2)
    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    try:
        child = subprocess.Popen([str(ROOT / 'kilix'), 'video', '--mute', '--loop', '--', '-literal.mp4'],
                                 stdin=slave, stdout=slave, stderr=slave, env=env)
        assert child.wait(timeout=10) == 7
        assert termios.tcgetattr(slave) == before
        arguments = json.loads(record.read_text())
        assert arguments[-2:] == ['--', '-literal.mp4']
        assert '--mute=yes' in arguments and '--loop-file=inf' in arguments
        assert '--no-config' in arguments and '--load-scripts=no' in arguments
        assert select.select([master], [], [], 1)[0]
        assert b'\x1b[?25h' in os.read(master, 65536)
    finally:
        os.close(master)
        os.close(slave)

print('PASS standalone commands: explicit tmux socket, literal I/O, Ralph mailbox, video PTY restoration and provenance')
