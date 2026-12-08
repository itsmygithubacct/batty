#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run audited standalone Kilix commands without initializing a frontend."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PROVIDER = ROOT / 'third_party/kilix-commands'


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise ValueError('missing standalone command')
    command = args.pop(0)
    if command == 'desktop-action':
        from kilix_model_commands import environment
        environment()
        import desktop_control
        raise SystemExit(desktop_control.main(args))
    # Do not let inherited Kilix storage select the installed host's media.
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    storage = Path(os.environ.get('BATTY_KILIX_STORAGE_HOME') or data / 'batty/kilix')
    os.environ['KILIX_STORAGE_HOME'] = str(storage.expanduser().absolute())
    if command == 'video' and args[:1] == ['--install-player']:
        if os.environ.get('BATTY_OFFLINE') == '1' and args[1:] != ['--help']:
            raise ValueError('player installation requires network access; BATTY_OFFLINE=1')
        os.environ['KILIX_MEDIA_BUILD_JOBS'] = os.environ.get('BUILD_JOBS', '2')
        script = PROVIDER / 'scripts/build-terminal-mpv.sh'
        os.execvp('bash', ['bash', str(script), *args[1:]])
    if command == 'ralph':
        # Keep queue/worker state separate from the installed Kilix instance.
        # An explicit --state-dir still selects the operator's requested queue.
        if '--state-dir' not in args and not any(arg.startswith('--state-dir=') for arg in args):
            state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
            args = ['--state-dir', str(state / 'batty/ralph'), *args]
    module = {'tmux': 'tmux_control', 'video': 'terminal_video', 'ralph': 'ralph'}[command]
    sys.path.insert(0, str(PROVIDER / 'config'))
    sys.argv = [f'kilix {command}', *args]
    runpy.run_path(str(PROVIDER / 'config' / (module + '.py')), run_name='__main__')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'kilix: {error}', file=sys.stderr)
        raise SystemExit(1)
