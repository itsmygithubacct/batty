#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Pinned model authority fixtures plus the Batty public storage boundary."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import kilix_model_commands as adapter

with tempfile.TemporaryDirectory(prefix='bt-models-') as temporary:
    base = Path(temporary)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('BATTY_', 'KILIX', 'GPU_TERMINAL', 'KITTY'))}
    env.update(HOME=str(base / 'home'), XDG_DATA_HOME=str(base / 'data'),
               XDG_STATE_HOME=str(base / 'state'), BATTY_OFFLINE='1',
               BATTY_KILIX_STORAGE_HOME=str(base / 'storage'))
    def run(*args, code=0):
        result = subprocess.run([str(ROOT / 'kilix'), *args], env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == code, (args, result.stdout, result.stderr)
        return result.stdout
    inventory = json.loads(run('models', 'list'))
    assert len(inventory['models']) == 43
    assert inventory['root'] == str(base / 'storage/data/desktop-apps')
    assert inventory['receipt_store'] == str(base / 'storage/license-receipts')
    model = inventory['models'][0]['id']
    json.loads(run('models', 'show', model))
    run('models', 'verify', model, code=1)
    run('models', 'install', model, code=1)
    pages = json.loads(run('wizard', '--json'))
    assert pages['pages'] and not (base / 'storage').exists(), 'inspection must not create storage'
    page = next(p for p in pages['pages'] if p['id'] == 'system-local-llm')
    assert page['default'] is None or page['default'] in {r['id'] for r in page['models']}
    run('wizard', 'answer', page['id'], 'yes', '--model', page['models'][0]['id'])
    assert json.loads(run('wizard', '--all', '--json'))['pending'][page['id']]['phase'] == 'planned'
    run('wizard', 'answer', page['id'], 'no')
    assert not json.loads(run('wizard', '--json'))['pending']
    assert not (base / 'storage/license-receipts').exists(), 'choice alone is not consent'

    with patch.dict(os.environ, env, clear=True):
        adapter.environment()
        # Upstream fixture tests choose their own authority root per case.
        os.environ.pop('KILIX_LICENSE_RECEIPTS', None)
        suite = unittest.TestSuite()
        # These tests exercise genuine signed/catalog-bound receipts with tiny
        # loopback/supplied fixtures. Upstream subprocess-layout tests have their
        # own host-root assumptions; Batty CLI paths are exercised above.
        excluded = {'test_list_and_show_are_read_only_on_real_packaged_authority',
                    'test_real_terminal_entrypoint_accept_decline_wrong_line_and_interrupt',
                    'test_real_terminal_supplied_install_needs_no_network',
                    'test_a_tampered_packaged_catalog_is_refused_on_the_consumer_path'}
        for name in ('test_content_models', 'test_model_wizard', 'test_wizard_licenses'):
            path = adapter.PROVIDER / 'tests' / (name + '.py')
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            def add(items):
                for item in items:
                    if isinstance(item, unittest.TestSuite):
                        add(item)
                    elif item._testMethodName not in excluded:
                        suite.addTest(item)
            add(unittest.defaultTestLoader.loadTestsFromModule(module))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful():
            raise SystemExit(1)
print('PASS model CLI inspection, storage isolation, pending choices and real authority fixtures')
