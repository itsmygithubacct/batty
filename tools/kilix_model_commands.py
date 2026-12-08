#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Adapt pinned model and setup commands to Batty's shared content provider."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
PROVIDER = ROOT / 'third_party/kilix-commands'


def environment():
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    storage = Path(os.environ.get('BATTY_KILIX_STORAGE_HOME') or data / 'batty/kilix').expanduser()
    if not storage.is_absolute():
        raise ValueError('Batty Kilix storage directory must be absolute')
    # No directories are created by inspection. Consumers get the same receipt
    # and catalog roots; ambient installed-Kilix roots cannot select them.
    os.environ['KILIX_STATE_LIBRARY'] = str(ROOT / 'build/libkilix-state.so')
    os.environ.update(KILIX_HOME=str(ROOT / 'third_party/kilix-desktop/src'),
                      GPU_TERMINAL_HOME=str(storage),
                      GPU_TERMINAL_SOURCE_HOME=str(storage / 'data/sources'),
                      KILIX_STORAGE_HOME=str(storage), KILIX_DATA_HOME=str(storage / 'data'),
                      KILIX_CONFIG_HOME=str(storage / 'config'),
                      KILIX_STATE_DIRECTORY=str(storage / 'state'),
                      KILIX95_STATE_HOME=str(storage / 'state'),
                      KILIX_LICENSE_RECEIPTS=str(storage / 'license-receipts'),
                      KILIX_CONTENT_ROOT=str(storage / 'data/desktop-apps'))
    os.environ.setdefault('XDG_STATE_HOME', str(Path.home() / '.local/state'))
    sys.path[:0] = [str(PROVIDER / 'config'), str(ROOT / 'third_party/kilix-desktop/src/config')]
    return storage


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    command = args.pop(0)
    environment()
    if command == 'models':
        import content_models
        if os.environ.get('BATTY_OFFLINE') == '1':
            options = content_models._parser().parse_args(args)
            if options.command == 'install' and not options.supplied:
                raise ValueError('offline model installation requires --from DIR')
        return content_models.main(args)
    import model_wizard as wizard
    wizard.launcher = lambda: str(ROOT / 'kilix')
    if os.environ.get('BATTY_OFFLINE') == '1':
        def refuse_acquisition(*args, **kwargs):
            raise ValueError('model acquisition is unavailable with BATTY_OFFLINE=1')
        wizard.run_command = refuse_acquisition
        finish = wizard.finish

        def finish_offline(*args, **kwargs):
            # The interactive wizard can add choices after this process starts.
            if wizard.pending():
                return refuse_acquisition()
            return finish(*args, **kwargs)

        wizard.finish = finish_offline
        import system_llm
        original_sizer = system_llm.sizer_executable
        system_llm.sizer_executable = lambda **kwargs: original_sizer(ensure=False)
    return wizard.main(args)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        print(f'kilix: {error}', file=sys.stderr)
        raise SystemExit(1)
