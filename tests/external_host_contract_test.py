#!/usr/bin/env python3
"""Audit installed pinned provider call sites without changing their trees.

Usage: python3 -B tests/external_host_contract_test.py PROVIDERS_DIR TUI_CHECKOUT
These external fixtures are optional release checks, never downloaded here.
"""
import importlib.util
import json
import io
import tarfile
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from kilix_graphical_desktop import PROVIDERS, BUNDLED
from kilix_content_app import application_spec
base=Path(sys.argv[1]).resolve();tui=Path(sys.argv[2]).resolve()
proof={}
for name,(_,_,revision,_) in PROVIDERS.items():
    source=base/('kilix-'+name+'-desktop')
    head=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    assert head==revision,(name,head,revision)
    # All reviewed call sites must match their committed pins.
    paths=['bin/kilix-icewm','src/kilix_icewm/session.py'] if name=='icewm' else ['src/launcher.c']
    for path in paths:
        assert (source/path).read_bytes()==subprocess.check_output(['git','-C',str(source),'show',revision+':'+path])
    proof[name]={'revision':head,'callsite_bytes_verified':True}
with tempfile.TemporaryDirectory(prefix='bt-provider-contracts-') as temporary:
    env={k:v for k,v in os.environ.items() if not k.startswith(('BATTY','KILIX','KITTY','GPU_TERMINAL','PLEB'))}
    env.update(KILIX_HOME=str(BUNDLED),HOME=temporary,XDG_CONFIG_HOME=temporary+'/config',
               XDG_STATE_HOME=temporary+'/state',PYTHONDONTWRITEBYTECODE='1',BATTY_OFFLINE='1')
    cap=base/'kilix-cap-desktop'
    result=subprocess.run([str(cap/'bin/kilix-cap'),'--launcher-test'],env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr+result.stdout
    proof['cap']['launcher_selftest']=result.stdout.strip()
    land=base/'kilix-land-desktop'
    text=(land/'src/launcher.c').read_text()
    for flag in ('KILIX_KITTEN','KILIX_RC_PASSWORD_FILE','--password-file','--type=tab','--self','--tab-title','--cwd'):
        assert flag in text,flag
    proof['land']['tab_argv_contract']='batty-kitten @ --password-file MARKER launch --type=tab --self --tab-title TITLE [--cwd CWD] -- ARGV'
    ice=base/'kilix-icewm-desktop'
    with patch.dict(os.environ,env,clear=True):
        module=runpy.run_path(str(ice/'bin/kilix-icewm'),run_name='batty_icewm_contract')
        assert module['_add_sdk_path']()==str(BUNDLED/'config')
        from kilix_sdk import require_compatible
        require_compatible(module['REQUIRED_SDK'])
        with patch('subprocess.run',return_value=SimpleNamespace(returncode=0)) as execute:
            assert module['_run_desktop']('/fixture/icewm-session',temporary+'/icewm')==0
            argv=execute.call_args.args[0];child_env=execute.call_args.kwargs['env']
            assert Path(argv[0]).resolve()==ROOT/'kilix'
            assert argv[1:]==['run','--fill','--desktop-session','/fixture/icewm-session']
            assert child_env['KILIX_RUN_AUTO_FIT']=='0' and child_env['KILIX_NO_PANE']=='0'
        proof['icewm']['actual_runner_call']=argv[1:]
    # TUI uses its actual pinned modules with Batty's existing adapter installed.
    ref=application_spec('kilix-file').ref
    archive=subprocess.check_output(['git','-C',str(tui),'archive',ref])
    pinned=Path(temporary)/'tui-pin';pinned.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:tar.extractall(pinned,filter='data')
    tui=pinned
    sys.path.insert(0,str(tui/'src'))
    import kilix_tui_entry
    kilix_tui_entry.adapt(tui)
    from kilix_tui import kitty_rc
    with patch('subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='kilix launch: opened 321\n')) as execute:
        assert kitty_rc.launch_tab(['/bin/echo','literal ; argv'],title='Provider title',cwd=temporary)==321
        argv=execute.call_args.args[0]
        assert argv[:6]==[str(ROOT/'kilix'),'launch','--type=tab','--self','--tab-title','Provider title']
        assert argv[-3:]==['--','/bin/echo','literal ; argv']
    proof['tui']={'revision':ref,'actual_adapter_call':'literal argv to Batty launch'}
print(json.dumps(proof,indent=2))
