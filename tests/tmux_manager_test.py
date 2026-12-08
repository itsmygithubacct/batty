#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Manager flags retain exact source checks and private owned registrations."""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT/'tools'))
import kilix_tmux_manager as manager

with tempfile.TemporaryDirectory(prefix='bt-tmux-manager-') as directory:
    storage = Path(directory).resolve()
    checkout = storage/'data/desktop-apps/kilix-tmux-manager'
    checkout.mkdir(parents=True)
    executable = checkout/'tmux_tui.py'
    executable.write_text('#!/usr/bin/python3\n')
    tb = checkout/'tmux-cli/tb.py'
    tb.parent.mkdir()
    tb.write_text('#!/usr/bin/python3\n')
    tb.chmod(0o700)
    env = {'HOME': str(storage), 'BATTY_KILIX_STORAGE_HOME': '~', 'BATTY_OFFLINE': '1'}
    with patch.dict(os.environ,env), patch.object(manager.app.Installer,'ready',return_value=str(executable)), \
         patch.object(manager,'verify_git_checkout') as verify, patch.object(manager.app,'launch') as launch:
        assert manager.main(['--install-only','--force-install','--with-tb']) == 0
        link = storage/'data/tmux-prefix/bin/tb'
        assert link.is_symlink() and link.resolve()==tb
        verify.assert_called_with(manager.app.TMUX_TUI_REPOSITORY,manager.app.TMUX_TUI_REF,str(checkout))
        launch.assert_not_called()
        manager.main(['--without-tb','--','--help'])
        assert not link.exists()
        assert launch.call_args.args[0] == [str(executable),'--help']
        link.write_text('foreign')
        try: manager.main(['--install-only','--with-tb'])
        except ValueError: pass
        else: raise AssertionError('foreign tb replaced')
        assert link.read_text()=='foreign'
print('PASS tmux manager source verification, force/install-only flags and private tb ownership')
