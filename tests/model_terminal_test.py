#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Public model adapter on a real PTY with tiny supplied bytes and real receipts."""
import os
from pathlib import Path
import sys
import tempfile
import json
ROOT=Path(__file__).resolve().parent.parent
sys.path[:0]=[str(ROOT/'tools'),str(ROOT/'third_party/kilix-commands/tests')]
import kilix_model_commands as adapter
with tempfile.TemporaryDirectory(prefix='bt-model-terminal-') as temporary:
    base=Path(temporary)
    os.environ['BATTY_KILIX_STORAGE_HOME']=str(base/'storage')
    adapter.environment()
    os.environ.pop('KILIX_LICENSE_RECEIPTS',None)
    import test_content_models as tests
    tests.ModelSetupTests.setUpClass()
    case=tests.ModelSetupTests();case.setUp()
    try:
        code='''
import os,socket,sys
from pathlib import Path
from unittest import mock
import kilix_model_commands as adapter
adapter.environment()
os.environ.pop('KILIX_LICENSE_RECEIPTS',None)
import test_content_models as tests
tests.ModelSetupTests.setUpClass()
case=tests.ModelSetupTests();case.setUp();case.environment.stop()
adapter.environment()
case.weights=Path(sys.argv[1],'data.bin').read_bytes()
spec=case.spec();catalog=case.catalog(spec)
def refuse(*args,**kwargs):raise AssertionError('supplied installation attempted network')
with mock.patch.object(case.api,'verified_packaged_catalog',return_value=catalog), mock.patch.object(case.api,'default_catalog',return_value=catalog), mock.patch.object(socket.socket,'connect',refuse), mock.patch.object(socket,'getaddrinfo',refuse):
    result=adapter.main(['models','install',spec.asset_id,'--from='+sys.argv[1]])
case.doCleanups()
raise SystemExit(result)
'''
        for label,answer,expected in [('accept','y\n'+case.typed()+'\n',0),('decline','n\n',1)]:
            root=base/label;held=root/'held';held.mkdir(parents=True);(held/'data.bin').write_bytes(b'tiny-public-asset\n')
            env=os.environ|{'BATTY_OFFLINE':'1','BATTY_KILIX_STORAGE_HOME':str(root/'storage'),
                'PYTHONPATH':os.pathsep.join([str(ROOT/'tools'),str(ROOT/'third_party/kilix-commands/tests'),str(ROOT/'third_party/kilix-commands/config'),str(ROOT/'third_party/kilix-desktop/src/config')])}
            status,output=case._drive_terminal(code,[str(held)],env,answer)
            assert status==expected,output
            receipts=list((root/'storage/license-receipts').glob('*.json'))
            assert len(receipts)==(1 if expected==0 else 0)
            if receipts:
                receipt=json.loads(receipts[0].read_text())
                assert receipt['context']['acceptance']['capture_mode']=='interactive-tty'
                assert list((root/'storage/data/desktop-apps/assets').rglob('data.bin'))
    finally:case.doCleanups()
print('PASS public model PTY exact consent/decline, offline supplied bytes, genuine private receipt and zero network')
