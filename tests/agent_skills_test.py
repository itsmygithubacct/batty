#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Explicit private skill registration never changes client configuration."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
ROOT=Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory(prefix='bt-skills-') as temporary:
    base=Path(temporary).resolve()
    env={k:v for k,v in os.environ.items() if not k.startswith(('KILIX','CODEX','CLAUDE','KIMI'))}
    env.update(HOME=str(base),BATTY_OFFLINE='1',BUILD_JOBS='2')
    def run(*args,code=0):
        result=subprocess.run([str(ROOT/'kilix'),'skills',*args],env=env,capture_output=True,text=True,timeout=15)
        assert result.returncode==code,(args,result.stdout,result.stderr)
        return result.stdout
    run('install','--agent','codex')
    skill=base/'.agents/skills/kilix/SKILL.md'
    assert skill.is_file() and 'native identity' in skill.read_text()
    assert '--expect-broker' not in skill.read_text()
    assert not (base/'.codex/config.toml').exists()
    run('install','--agent','codex')
    run('list','--agent','codex')
    run('remove','--agent','codex')
    assert not skill.exists()
print('PASS explicit adapted skills install/list/idempotence/remove and no client config edits')
