#!/usr/bin/env python3
"""Real panes, durable receipts, guarded dispatch and surviving-child identity."""
import json
import os
from pathlib import Path
import struct
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from control import request, Rejected
from kilix_agent_host import Client, HostError
from kilix_frame_source import FrameSource, _connect_owner
from local_process import process_stat


def until(fn, proc=None):
    end=time.monotonic()+12
    while time.monotonic()<end:
        v=fn()
        if v:return v
        if proc is not None:assert proc.poll() is None
        time.sleep(.03)
    raise AssertionError('agent host deadline')


def refuses(fn):
    try:fn()
    except (HostError, Rejected):return
    raise AssertionError('operation unexpectedly accepted')


with tempfile.TemporaryDirectory(prefix='bt-agent-host-') as directory:
    base=Path(directory);ready=base/'ready';report=base/'context.json'
    owners=os.environ['BATTY_TEST_SESSION_DIR']
    # Keep fixed receipt IDs private to this run, including external Client calls.
    os.environ['XDG_STATE_HOME']=str(base/'state')
    env=os.environ|{'BATTY_CONTROL_DIR':str(base/'registry'),
        'BATTY_KILIX_CONFIG':str(ROOT/'tests/window_launch_config.bash'),
        'BATTY_WINDOW_LAUNCH_READY':str(ready),'BATTY_KILIX_SKIP_INITIAL_RECOVERY':'1',
        'BATTY_TRANSCRIPT_ENABLED':'0','BATTY_SESSION_DIR':owners}
    for key in ('BATTY_CONTROL','KITTY_WINDOW_ID','KITTY_PID','BATTY_COMPAT_GROUP'):env.pop(key,None)
    procs=[];owned_sessions={'agent-host'}
    with (base/'log').open('w+') as log:
        try:
            front=subprocess.Popen([str(ROOT/'kilix'),'--session','agent-host','--',sys.executable,
                str(ROOT/'tests/agent_host_client.py'),str(report)],env=env,stdout=log,stderr=log);procs.append(front)
            until(lambda:ready.exists() and report.exists(),front)
            endpoint,caller=ready.read_text().split();caller=int(caller)
            first=json.loads(report.read_text());assert first['spoof_rejected']
            assert first['context']['identity_basis']=='process_ancestry'
            client=Client(endpoint,caller)
            identity=client.context()['caller'];assert identity['pane_id']==caller
            before=len(client.snapshot())
            preview=client.execute('pane.open',{'argv':['/bin/cat'],'expect_caller':identity},'dry-preview',dry_run=True)
            assert preview['state']=='validated' and len(client.snapshot())==before
            refuses(lambda:client.status('dry-preview'))
            refuses(lambda:client.execute('pane.open',{'argv':['/bin/cat'],'expect_caller':identity|{'frontend_epoch':'0'}}))
            receipt=client.execute('pane.open',{'argv':['/bin/cat'],'title':'Agent target'},'open-target')
            assert receipt['state']=='accepted',receipt
            target=receipt['facts']['created_pane_id'];expected=receipt['target']
            owned_sessions.add(expected['session'])
            assert not receipt['facts']['ready'] and not receipt['facts']['agent_acknowledged']
            body={'target':target,'expect':expected,'text':'delivery-unique-α','submit':True}
            delivered=client.execute('agent.deliver',body,'delivery-one')
            assert delivered['state']=='accepted' and delivered['facts']['submit_accepted'],delivered
            assert client.execute('agent.deliver',body,'delivery-one')==delivered
            assert client.status('delivery-one')==delivered
            refuses(lambda:client.execute('agent.deliver',body|{'text':'different'},'delivery-one'))
            refuses(lambda:client.execute('agent.deliver',body|{'expect':expected|{'session_epoch':'0000000000000000'}}))
            until(lambda:'delivery-unique-α' in client.capture(target,expected)['text'])
            deferred=client.execute('agent.deliver',{'target':target,'expect':expected,
                'text':'deferred-check','submit':True,'submit_key':'Tab'},'deferred-tab')
            assert deferred['state']=='accepted' and deferred['facts']['submit_key']=='Tab'
            assert deferred['facts']['submit_accepted'] and not deferred['facts']['agent_acknowledged']

            # Lost response after native submission is uncertain and cannot replay.
            from kilix_agent_host import request as native_request
            def lost(*a,**kw):
                value=native_request(*a,**kw)
                if a[1]=='guarded':raise TimeoutError('simulated response loss')
                return value
            with patch('kilix_agent_host.request',side_effect=lost):
                uncertain=client.execute('agent.key',{'target':target,'expect':expected,'key':'Enter'},'lost-response')
            assert uncertain['state']=='uncertain',uncertain
            assert client.execute('agent.key',{'target':target,'expect':expected,'key':'Enter'},'lost-response')==uncertain
            assert uncertain['facts']['host_accepted'] is None
            def owner_failed(*a,**kw):
                if a[1]=='guarded':raise Rejected('Could not deliver pane input')
                return native_request(*a,**kw)
            with patch('kilix_agent_host.request',side_effect=owner_failed):
                failed=client.execute('agent.key',{'target':target,'expect':expected,'key':'Tab'},'owner-failed')
            assert failed['state']=='uncertain' and failed['facts']['host_accepted'] is None

            def old_host(*a,**kw):
                if a[1]=='ping':return {'operations':['list','events'], 'read_only':False}
                return native_request(*a,**kw)
            with patch('kilix_agent_host.request',side_effect=old_host):
                assert not Client(endpoint,caller).context()['backend']['mutable']
                refuses(lambda:Client(endpoint,caller).execute('pane.open',{'argv':['/bin/cat']},dry_run=True))
            # Native guards reject stale epochs independently of Python checks.
            guard=struct.pack('<BQQQQ',4,int(identity['frontend_epoch'],16),caller,
                              int(identity['session_epoch'],16),int(expected['session_epoch'],16)^1)
            refuses(lambda:request(endpoint,'guarded',target,guard+b'must-not-arrive'))
            # Read-only and observer endpoints cannot authorize delivery.
            observer_ready=base/'observer-ready'
            observer=subprocess.Popen([str(ROOT/'kilix'),'--observe','agent-host'],
                env=env|{'BATTY_WINDOW_LAUNCH_READY':str(observer_ready)},stdout=log,stderr=log);procs.append(observer)
            until(observer_ready.exists,observer)
            observer_endpoint,observer_id=observer_ready.read_text().split();observer_id=int(observer_id)
            viewer=Client(observer_endpoint,observer_id); observed=viewer.context()['caller']
            assert viewer.context()['caller_observe']
            refuses(lambda:viewer.execute('agent.key',{'target':observer_id,'expect':observed,'key':'Enter'}))
            viewer._snapshot()
            refuses(lambda:viewer._guard('send',viewer.origin,b'must-not-arrive'))
            observer_guard=struct.pack('<BQQQQ',4,int(observed['frontend_epoch'],16),observer_id,
                int(observed['session_epoch'],16),int(observed['session_epoch'],16))
            refuses(lambda:request(observer_endpoint,'guarded',observer_id,observer_guard+b'must-not-arrive'))
            observer.terminate();observer.wait(timeout=5)
            # Frontend replacement: child survives, route/pane changes, owner stays.
            front.kill();front.wait(timeout=5)
            def detached():
                with FrameSource(owners,'agent-host') as source:return source.latest_words[19]==0
            until(detached);ready.unlink()
            replacement=subprocess.Popen([str(ROOT/'kilix'),'--attach','agent-host'],env=env,stdout=log,stderr=log);procs.append(replacement)
            until(ready.exists,replacement);second_endpoint,second_pane=ready.read_text().split()
            request(second_endpoint,'send',int(second_pane),b'next\n')
            until(lambda:json.loads(report.read_text())['counter']==1,replacement)
            second=json.loads(report.read_text())['context']['caller']
            assert second['pane_id']!=identity['pane_id'] and second['frontend_epoch']!=identity['frontend_epoch']
            assert second['pid']==identity['pid'] and second['session_epoch']==identity['session_epoch']
            print('PASS native agent context, receipts, observer rejection, stale epoch guard and reattachment')
        except BaseException:
            log.flush();log.seek(0);print(log.read(),file=sys.stderr);raise
        finally:
            for proc in reversed(procs):
                if proc.poll() is None:proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

            # Termination acknowledgment precedes process exit. Keep the private
            # root alive until each exact test owner has actually stopped.
            for name in owned_sessions:
                try:
                    with _connect_owner(owners,name) as connection:
                        pid,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                    assert uid==os.geteuid()
                    start=process_stat(pid)
                except (OSError,ValueError):
                    continue
                subprocess.run([str(ROOT/'batty'),'--terminate',name,'--session-dir',owners],
                               env=env,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
                deadline=time.monotonic()+10
                while True:
                    try:alive=process_stat(pid)==start
                    except (OSError,ValueError):alive=False
                    if not alive:break
                    assert time.monotonic()<deadline,'test owner did not stop'
                    time.sleep(.02)
