#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run a local echo fixture through the public headless session worker."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

with tempfile.TemporaryDirectory(prefix='bt-session-cli-') as directory:
    base = Path(directory).resolve()
    binary = base / 'bin'
    binary.mkdir()
    fixture = binary / 'codex'
    fixture.write_text('#!/usr/bin/python3\nimport sys\nfrom pathlib import Path\n'
                       'assert sys.argv[1] == "exec" and sys.argv[-1] == "-"\n'
                       'Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_bytes(sys.stdin.buffer.read())\n')
    fixture.chmod(0o700)
    env = dict(HOME=str(base), PATH=str(binary) + ':/usr/bin:/bin',
               XDG_STATE_HOME=str(base / 'state'), XDG_DATA_HOME=str(base / 'data'),
               KILIX_AGENT_RUNS_HOME=str(base / 'foreign'), BATTY_OFFLINE='1')

    def run(*args, code=0):
        done = subprocess.run([ROOT / 'kilix', 'session', *args], cwd=base, env=env,
                              capture_output=True, text=True, timeout=25)
        assert done.returncode == code, (args, done.stdout, done.stderr)
        return done.stdout

    assert json.loads(run('providers'))['providers'][0]['path'] == str(fixture)
    assert json.loads(run('grid', 'list'))['grids'] == []
    assert run('grid', 'enabled', code=1).strip() == 'off'
    prompt = 'fixture only\n雪\n'
    result = json.loads(run('launch', 'codex', '--background', '--headless', '--prompt', prompt))
    result = json.loads(run('wait', result['run_id'], '--timeout', '15'))
    assert Path(result['run_dir']).is_relative_to(base / 'data/batty/kilix/agent-runs')
    assert (Path(result['run_dir']) / 'final.txt').read_bytes() == prompt.encode(), result
    assert not (base / 'foreign').exists()

print('PASS headless session lifecycle, private worker records and exact fixture stdin')
