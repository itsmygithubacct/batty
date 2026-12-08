#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Run Kilix's pane and tab CLI through Batty's private control adapter."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def main():
    # Select the host before importing the SDK, which caches its adapter path.
    os.environ['KILIX_KITTEN'] = str(ROOT / 'batty-kitten')
    os.environ['KITTY_LISTEN_ON'] = 'batty'
    sys.path.insert(0, str(ROOT / 'third_party/kilix-desktop/src/config'))
    from kilix_sdk.panes import PaneError
    from remote import main as dispatch

    try:
        return dispatch(sys.argv[1:])
    except (PaneError, OSError, subprocess.SubprocessError) as error:
        print(f'kilix {" ".join(sys.argv[1:2])}: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
