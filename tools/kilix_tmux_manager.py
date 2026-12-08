#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Install and launch the pinned manager with optional private tb registration."""
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import sys

import kilix_content_app as app
from kilix_apps import private_directory
from kilix_content import verify_git_checkout


def register_tb(storage, target, mode):
    prefix = Path(private_directory(storage / 'data/tmux-prefix'))
    bindir = Path(private_directory(prefix / 'bin'))
    link = bindir / 'tb'
    directory = os.open(bindir, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            owned = os.readlink('tb', dir_fd=directory) == str(target)
        except FileNotFoundError:
            if mode == 'install':
                os.symlink(target, 'tb', dir_fd=directory)
        except OSError as exc:
            raise ValueError('private tb registration is not a managed symlink') from exc
        else:
            if not owned:
                raise ValueError('private tb registration belongs to another executable')
            if mode == 'remove':
                os.unlink('tb', dir_fd=directory)
    finally:
        os.close(directory)
    return link


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    install_only = False
    mode = None
    while args:
        if args[0] == '--install-only':
            install_only = True
        elif args[0] == '--force-install':
            pass  # Always revalidate the exact source closure and republish below.
        elif args[0] in ('--with-tb', '--without-tb'):
            mode = 'install' if args[0] == '--with-tb' else 'remove'
        elif args[0] == '--':
            args.pop(0)
            break
        else:
            break
        args.pop(0)
    if install_only and args:
        raise ValueError('--install-only does not accept manager arguments')
    spec = replace(app.application_spec('kilix-tmux-manager'), source_type='git',
                   repository=app.TMUX_TUI_REPOSITORY, ref=app.TMUX_TUI_REF,
                   binary='tmux_tui.py', command=(), dependency_hint='needs Python 3 and tmux')
    root = Path(app.apps_root(create=False))
    if os.environ.get('BATTY_OFFLINE') == '1' and not root.is_dir():
        raise ValueError('manager is not installed in Batty storage; offline installation is unavailable')
    installer = app.Installer(app.apps_root())
    executable = installer.ready(spec)
    if not executable:
        if os.environ.get('BATTY_OFFLINE') == '1':
            raise ValueError('manager is not installed in Batty storage; offline installation is unavailable')
        executable = installer.ensure(spec)
    checkout = Path(executable).parent
    verify_git_checkout(spec.repository, spec.ref, str(checkout))
    tb = checkout / 'tmux-cli/tb.py'
    if not tb.is_file() or not os.access(tb, os.X_OK):
        raise ValueError('pinned tmux-cli executable is missing')
    if mode:
        link = register_tb(root.parent.parent, tb, mode)
        if mode == 'install':
            print(f'tb: {link}', file=sys.stderr)
    if install_only:
        print(executable)
        return 0
    app.launch([executable, *args], spec, 'current', '')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, app.InstallError) as error:
        print(f'kilix tmux: {error}', file=sys.stderr)
        raise SystemExit(1)
