#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Round-trip Batty settings and documents, refusing foreign/unsafe archives."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory(prefix='bt-backup-') as temporary:
    base = Path(temporary)
    storage = base / 'storage'
    settings = base / 'settings.conf'
    env = os.environ | {'HOME': str(base), 'BATTY_OFFLINE': '1',
                        'BATTY_KILIX_STORAGE_HOME': str(storage),
                        'GPU_TERMINAL_SETTINGS_FILE': str(settings),
                        'KILIX_STORAGE_HOME': str(base / 'foreign')}

    def run(*args, code=0):
        result = subprocess.run([str(ROOT / 'kilix'), 'backup', *args], env=env,
                                capture_output=True, text=True, timeout=15)
        assert result.returncode == code, (args, result.stdout, result.stderr)
        return result.stdout

    run('--help')
    assert not storage.exists()
    files = {'config/kilix.env': 'KILIX_NO_SOUND=1\n',
             'config/default-desktop': 'xp\n', 'state/desktop-layout.json': '{}\n',
             'data/desktop/document.txt': 'document 雪',
             'data/desktop-xp/document.txt': 'XP document',
             'state/document-recovery/unsaved.txt': 'excluded'}
    for name, content in files.items():
        path = storage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    settings.write_text('KILIX_CHROME_TAB_BAR_EDGE=top\n')
    (storage / 'data/desktop/symlink').symlink_to(settings)
    archive = base / 'backup.tar.gz'
    run('create', '--output', str(archive))
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        assert names.count('kilix/kilix.env') == 1
        assert 'kilix95/config/kilix.env' not in names
        assert not any('document-recovery' in name or name.endswith('symlink') for name in names)
        manifest = json.load(tar.extractfile('manifest.json'))
        assert manifest['format'] == 'batty.kilix.backup/v1'
    settings.write_text('KILIX_CHROME_TAB_BAR_EDGE=bottom\n')
    document = storage / 'data/desktop/document.txt'
    document.write_text('changed')
    run('restore', str(archive))
    assert document.read_text() == 'changed', 'restore requires --yes'
    source = base / 'alternate'
    main = source / 'desktop/main.py'
    main.parent.mkdir(parents=True)
    main.write_text('import time; print("ready", flush=True); time.sleep(30)\n')
    desktop = subprocess.Popen([sys.executable, '-B', str(main)], stdout=subprocess.PIPE,
                               env=env | {'KILIX_HOME': str(source), 'KILIX_KITTEN': str(ROOT / 'batty-kitten')})
    try:
        assert desktop.stdout.readline() == b'ready\n'
        run('restore', str(archive), '--yes', code=3)
        assert document.read_text() == 'changed'
    finally:
        desktop.terminate()
        desktop.wait(timeout=5)
    run('restore', str(archive), '--yes')
    assert document.read_text() == files['data/desktop/document.txt']
    assert settings.read_text() == 'KILIX_CHROME_TAB_BAR_EDGE=top\n'
    assert list((base / 'batty-backups').glob('*.tar.gz')), 'replacement safety backup missing'
    document.unlink()
    document.symlink_to(base / 'outside')
    run('restore', str(archive), '--yes', code=2)
    assert not (base / 'outside').exists()
    document.unlink()

    # A correct digest cannot authorize reinterpretation of installed Kilix's
    # path mapping. Nor may a member escape any mapped root.
    for label, fmt, extra in [('foreign', 'kilix.backup/v1', None),
                              ('escape', 'batty.kilix.backup/v1', '../escape')]:
        target = base / (label + '.tar.gz')
        with tarfile.open(archive) as source, tarfile.open(target, 'w:gz') as output:
            for member in source:
                data = source.extractfile(member).read()
                if member.name == 'manifest.json':
                    value = json.loads(data)
                    value['format'] = fmt
                    data = json.dumps(value).encode()
                member.size = len(data)
                output.addfile(member, io.BytesIO(data))
            if extra:
                info = tarfile.TarInfo(extra)
                info.size = 1
                output.addfile(info, io.BytesIO(b'x'))
        run('restore', str(target), '--yes', code=2)
    assert not (base / 'foreign').exists()
    converted = base / 'converted.tar.gz'
    run('import', str(base / 'foreign.tar.gz'), '--output', str(converted))
    assert not document.exists(), 'conversion must not restore'
    run('list', str(converted))
    run('restore', str(converted), '--yes')
    assert document.read_text() == files['data/desktop/document.txt']
    run('import', str(base / 'foreign.tar.gz'), '--output', str(converted), code=2)
    run('import', str(base / 'escape.tar.gz'), '--output', str(base / 'bad-import.tar.gz'), code=2)
print('PASS backup: private mapping, XP documents, safety copy, explicit restore, symlink/traversal/foreign-format refusal')
