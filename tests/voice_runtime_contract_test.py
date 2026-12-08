#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Voice consumers must select the pinned licence-aware runtime closure."""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'tools'))
import kilix_voice as voice
with tempfile.TemporaryDirectory(prefix='bt-voice-contract-') as temporary:
    root=Path(temporary)
    with patch.dict(os.environ,{'BATTY_KILIX_STORAGE_HOME':str(root),'BATTY_OFFLINE':'1'}):
        absent = root / 'unused-storage'
        with patch.dict(os.environ, {'BATTY_KILIX_STORAGE_HOME': str(absent)}):
            assert voice.install_runtime(['--print-refs']).returncode == 0
            assert not absent.exists()
        env=voice.environment()
        assert env['KILIX_CONTENT_ROOT']==str(root/'data/desktop-apps')
        assert env['KILIX_LICENSE_RECEIPTS']==str(root/'license-receipts')
        executable=root/'data/voice/prefix/bin/kilix-tts'
        executable.parent.mkdir(parents=True);executable.write_text('#!/bin/sh\nexit 0\n');executable.chmod(0o700)
        stamp=root/'state/kilix-voice-install.refs';stamp.parent.mkdir()
        stamp.write_text('kilix-voice=old-runtime\n')
        assert voice.installed_tool('tts') is None
        with patch.object(voice.subprocess,'run') as run:
            try: voice.tool_command('tts',['--prepare-system-voice'])
            except ValueError as error: assert 'BATTY_OFFLINE' in str(error)
            else: raise AssertionError('old runtime accepted')
            run.assert_not_called()
        stamp.write_text('kilix-voice='+voice.REF+'\nlibvosk=skipped\nmodel-small-en-us=skipped\n')
        (executable.parent/'kilix-stt').symlink_to(executable)
        assert voice.installed_tool('stt') is None
        assert voice.tool_command('tts',['--help'])==[str(executable),'--help']
print('PASS voice receipt/root propagation, pinned runtime selection and offline acquisition refusal')
