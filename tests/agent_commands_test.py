#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Public native agent CLI against an isolated live frontend and caller."""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent

def until(check, process):
    deadline=time.monotonic()+45
    while time.monotonic()<deadline:
        value=check()
        if value:return value
        assert process.poll() is None
        time.sleep(.03)
    raise AssertionError('public agent CLI deadline')

with tempfile.TemporaryDirectory(prefix='bt-agent-cli-') as temporary:
    base=Path(temporary);ready=base/'ready'
    env={k:v for k,v in os.environ.items() if not k.startswith(('BATTY_', 'KILIX', 'KITTY', 'GPU_TERMINAL'))}
    env.update(BATTY_OFFLINE='1',BUILD_JOBS='2',BATTY_CONTROL_DIR=str(base/'controls'),
               BATTY_KILIX_STORAGE_HOME=str(base/'storage'),XDG_STATE_HOME=str(base/'state'),
               BATTY_SESSION_DIR=str(base/'owners'),
               BATTY_KILIX_CONFIG=str(ROOT/'tests/window_launch_config.bash'),
               BATTY_WINDOW_LAUNCH_READY=str(ready),BATTY_KILIX_SKIP_INITIAL_RECOVERY='1',
               BATTY_TRANSCRIPT_ENABLED='0',GPU_TERMINAL_SETTINGS_FILE=str(base/'settings'))
    def run(*args,body=None,code=0):
        done=subprocess.run([str(ROOT/'kilix'),*args],env=env,input=json.dumps(body) if body else None,
                            capture_output=True,text=True,timeout=20)
        assert done.returncode==code,(args,done.stdout,done.stderr)
        return done.stdout
    (base/'owners').mkdir(mode=0o700)
    (base/'settings').write_text('KILIX_TRANSCRIPT=off\n')
    log=(base/'log').open('w+')
    front=subprocess.Popen([str(ROOT/'kilix'),'--session','agent-cli','--','/bin/cat'],env=env,stdout=log,stderr=log)
    try:
        try:
            until(ready.exists,front)
        except AssertionError:
            log.flush()
            log.seek(0)
            raise AssertionError(log.read()[-4096:])
        endpoint,caller=ready.read_text().split();caller=int(caller)
        def control(*args,**kwargs):
            return run('agent-control','--socket',endpoint,'--caller-pane',str(caller),*args,**kwargs)
        facts=json.loads(control('context'));identity=facts['caller']
        assert identity['schema']=='batty.pane-identity/v1'
        source={'pane_id':caller,'identity':identity}
        request=dict(schema='batty.actions/v1',operation_id='cli-open',operation='pane.open',
                     source=source,target=source,params={'argv':['/bin/cat'],'cwd':str(base),
                                                       'title':'CLI target','placement':'new-tab'})
        preview=json.loads(run('action','--socket',endpoint,'--request-json','-',body=request|{'dry_run':True}))
        assert preview['status']=='planned'
        assert not list((base/'state').rglob('cli-open.json'))
        created=json.loads(run('action','--socket',endpoint,'--request-json','-',body=request))
        assert created['status']=='created' and created['pane_created_verified']
        assert not created['completion_verified'] and not created['delivery_verified']
        same=json.loads(run('action','--socket',endpoint,'--request-json','-',body=request))
        assert same==created
        run('action','--socket',endpoint,'--request-json','-',body=request|{'params':request['params']|{'title':'different'}},code=1)
        target=created['pane_id']
        target_identity=json.loads(control('context','--target',str(target)))['target']
        blocked=json.loads(control('deliver',str(target),'--expect-identity',json.dumps(target_identity),
                                   '--message-id','fixture-blocked','--text','fixture payload',code=1))
        assert blocked['status']=='blocked' and not blocked['delivery_verified'], blocked
        assert 'foreground' in blocked['error'], blocked
        control('send',str(caller),'--expect-identity',json.dumps(identity),'--text','self',code=1)
        sent=json.loads(control('send',str(target),'--expect-identity',json.dumps(target_identity),
                               '--text','actual Unicode 雪','--submit','--operation-id','cli-send'))
        assert sent['facts']['text_accepted'] and sent['facts']['submit_accepted']
        assert not sent['facts']['agent_completed']
        until(lambda:'actual Unicode 雪' in control('dump',str(target)),front)
        control('send',str(target),'--expect-identity',json.dumps(target_identity|{'session_epoch':'0'}),
                '--text','reject stale',code=1)
        control('key',str(target),'--expect-identity',json.dumps(target_identity),'up')
        control('key',str(target),'--expect-identity',json.dumps(target_identity),'enter')
        status=json.loads(run('action','--socket',endpoint,'--request-json','-',
                             body=request|{'operation':'operation.status','params':{}}))
        assert status['pane_id']==target
        # Render a controlled composer on a PTY. This fixture only echoes bytes.
        renderer = base / 'codex'
        renderer.write_text("""#!/usr/bin/python3
import os, tty
tty.setraw(0)
history = draft = b''
while True:
    os.write(1, b'\\x1b[2J\\x1b[H' + history + b'\\r\\n\\x1b[1m' + '›'.encode()
             + b'\\x1b[0m ' + (draft or b'\\x1b[2mplaceholder\\x1b[0m') + '\\r\\n  GPT-fixture · local'.encode())
    data = os.read(0, 4096)
    if data == b'\\r':
        history, draft = draft, b''
    else:
        draft += data
""")
        renderer.chmod(0o700)
        opened = json.loads(run('action','--socket',endpoint,'--request-json','-',body=request |
                                dict(operation_id='echo-renderer', params=dict(request['params'],argv=[str(renderer)]))))
        echo_id = opened['pane_id']
        until(lambda:'GPT-fixture' in control('dump',str(echo_id)),front)
        echo_identity = json.loads(control('context','--target',str(echo_id)))['target']
        delivery = ('deliver', str(echo_id), '--expect-identity', json.dumps(echo_identity),
                    '--message-id', 'local-check', '--text', 'fixture')
        verified = json.loads(control(*delivery))
        assert verified['delivery_verified'] and not verified['completion_verified'], verified
        assert json.loads(control(*delivery))['duplicate']
        # A selected workflow registry can be inspected with no live agent/model.
        registry=base/'registry.json'
        registry.write_text(json.dumps({'schema':'kilix.agent-workflows/v1','workflows':{}}))
        assert json.loads(run('agent','--registry',str(registry),'list'))['workflows']=={}
    finally:
        front.terminate()
        try:front.wait(timeout=5)
        except subprocess.TimeoutExpired:front.kill();front.wait()
        sys.path.insert(0,str(ROOT/'tools'))
        from kilix_frame_source import _connect_owner
        from local_process import process_stat
        owners=env['BATTY_SESSION_DIR']
        for endpoint in Path(owners).glob('*.sock'):
            try:
                with _connect_owner(owners,endpoint.stem) as connection:
                    pid,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                assert uid==os.geteuid()
                start=process_stat(pid)
            except (OSError,ValueError):continue
            cleanup=subprocess.run([str(ROOT/'batty'),'--terminate',endpoint.stem,'--session-dir',owners],
                                   env=env,capture_output=True,text=True,timeout=15)
            assert cleanup.returncode==0,(cleanup.stdout,cleanup.stderr)
            deadline=time.monotonic()+10
            while True:
                try: alive=process_stat(pid)==start
                except (OSError,ValueError): alive=False
                if not alive: break
                assert time.monotonic()<deadline,'test owner did not stop'
                time.sleep(.02)
        log.close()
print('PASS public agent context, native identity, dry-run, action receipts/replay/conflict, literal input/capture, stale/self refusal, verified PTY composer and duplicate receipt, workflow registry lookup')
