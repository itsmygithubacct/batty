#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Back up Batty's settings and bundled desktop documents using the Kilix codec."""
import argparse
import importlib.util
import io
import json
import tarfile
import tempfile
import os
from pathlib import Path
import sys

from kilix_settings import settings_path

ROOT = Path(__file__).resolve().parent.parent


def codec():
    path = ROOT / 'third_party/kilix-commands/config/kilix_sdk/backup.py'
    spec = importlib.util.spec_from_file_location('batty_backup_codec', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Different roots must not silently reinterpret an installed Kilix archive.
    module.FORMAT = 'batty.kilix.backup/v1'
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    storage = Path(os.environ.get('BATTY_KILIX_STORAGE_HOME') or data / 'batty/kilix').expanduser()
    if not storage.is_absolute():
        raise ValueError('Batty Kilix storage directory must be absolute')
    module.sources = lambda: [
        ('settings.conf', str(settings_path())),
        ('kilix/kilix.env', str(storage / 'config/kilix.env')),
        ('kilix95/config', str(storage / 'config')),
        ('kilix95/state', str(storage / 'state')),
        ('desktop', str(storage / 'data/desktop')),
        ('desktop-xp', str(storage / 'data/desktop-xp')),
    ]
    original_walk = module._walk

    def walk(name, path):
        for entry in original_walk(name, path):
            # Keep the canonical name for launch-setting review, once only.
            if entry[0] != 'kilix95/config/kilix.env':
                yield entry

    module._walk = walk
    module.default_directory = lambda: str(Path.home() / 'batty-backups')
    module.desktop_running = desktop_running
    return module


def desktop_running():
    """A bundled desktop can overwrite restored config when it next saves."""
    bundled = ROOT / 'third_party/kilix-desktop/src/desktop/main.py'
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    storage = Path(os.environ.get('BATTY_KILIX_STORAGE_HOME') or data / 'batty/kilix').expanduser()
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            argv = (process / 'cmdline').read_bytes().split(b'\0')
            if any(b'/desktop-providers/' in arg for arg in argv):
                env = (process / 'environ').read_bytes().split(b'\0')
                if b'KILIX_STORAGE_HOME=' + os.fsencode(storage) in env:
                    return True
            for arg in argv[1:4]:
                if not arg.endswith(b'/desktop/main.py'):
                    continue
                entrypoint = Path(os.fsdecode(arg)).resolve()
                if entrypoint == bundled:
                    return True
                # The launcher sets both variables for --source desktops, even
                # when the backup runs from a shell with a different environment.
                env = (process / 'environ').read_bytes().split(b'\0')
                if b'KILIX_STORAGE_HOME=' + os.fsencode(storage) in env:
                    return True
                if (b'KILIX_HOME=' + os.fsencode(entrypoint.parent.parent) in env
                        and b'KILIX_KITTEN=' + os.fsencode(ROOT / 'batty-kitten') in env):
                    return True
        except (OSError, ValueError):
            continue
    return False


def main(argv):
    module = codec()
    if argv[:1] != ['import']:
        return module.main(argv)
    parser = argparse.ArgumentParser(prog='kilix backup import',
        description='Convert a validated installed-Kilix archive to Batty paths; does not restore it.')
    parser.add_argument('archive')
    parser.add_argument('--output', required=True)
    args = parser.parse_args(argv[1:])
    module.FORMAT = 'kilix.backup/v1'
    try:
        manifest, payload = module.read(args.archive)
    except module.BackupError as error:
        raise ValueError(str(error)) from error
    manifest['format'] = 'batty.kilix.backup/v1'
    manifest['imported_from'] = 'kilix.backup/v1'
    output = Path(args.output).expanduser().absolute()
    # Publish without clobbering either the source archive or an existing file.
    fd, temporary = tempfile.mkstemp(prefix='.batty-import-', dir=output.parent)
    try:
        with os.fdopen(fd, 'wb') as raw, tarfile.open(fileobj=raw, mode='w:gz') as archive:
            for name, content in [(module.MANIFEST, json.dumps(manifest).encode()), *sorted(payload.items())]:
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(content), 0o600
                archive.addfile(member, io.BytesIO(content))
        os.link(temporary, output)
    finally:
        os.unlink(temporary)
    print(output)
    print('Review with kilix backup list before restore --yes.')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (OSError, ValueError) as error:
        print(f'kilix backup: {error}', file=sys.stderr)
        raise SystemExit(2)
