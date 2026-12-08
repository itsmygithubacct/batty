#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Paragraph context, hit testing, reflow and edge scrolling through a real owner."""
from array import array
import threading
import errno
import fcntl
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from kilix_frame_source import FrameSource, HEADER, HELLO, SEALS, packet, receive, _connect_owner
from kilix_input_source import InputSource

child = r'''
import os,sys,tty
tty.setraw(0)
os.write(1,b'READY')
while True:
    command=os.read(0,1)
    if not command: break
    if command==b'w': text='\x1bc\x1b[?25lאבגד..הx'
    elif command==b'h': text='\x1bc\x1b[?25lאבגד\r\n..הx'
    elif command==b's': text='\x1bc\x1b[?25lאבגד..הx\r\nend'
    elif command==b'c': text='\x1bc\x1b[?25l....????ABCD'
    elif command==b'u': text='\x1b[2;1Hאבגד'
    elif command==b'n': text='\x1bc\x1b[?25l1234אבגד'
    else: continue
    os.write(1,text.encode())
'''

def layout(frame):
    data=os.pread(frame.fd,frame.size,0)
    assert struct.unpack_from('<I',data,8)[0]==3, 'owner did not publish authoritative paragraph codec'
    cols,rows=frame.columns,frame.rows
    count=cols*rows
    start=len(data)-(4+rows+3*count)
    policy=struct.unpack_from('<I',data,start)[0]
    flags=list(data[start+4:start+4+rows])
    maps=[];levels=[]
    for y in range(rows):
        values=[struct.unpack_from('<HB',data,start+4+rows+3*(y*cols+x)) for x in range(cols)]
        maps.append([v[0] for v in values]);levels.append([v[1] for v in values])
    cells,cps=struct.unpack_from('<II',data,52);title=struct.unpack_from('<I',data,68)[0]
    points=struct.unpack_from('<'+'I'*cps,data,860+title+31*cells)
    text=[]
    for i in range(cells):
        offset,length=struct.unpack_from('<II',data,860+title+31*i)
        text.append(''.join(chr(c) for c in points[offset:offset+length]))
    return maps,levels,flags,policy,text

def wait(observer,predicate):
    deadline=time.monotonic()+6
    while True:
        result=layout(observer.frame)
        if predicate(result): return result
        assert time.monotonic()<deadline, result
        frame=observer.poll(30)
        if frame:
            observer.frame.close(); observer.frame=frame

def pointer(writer,action,x,y):
    writer.intent((3,action,0,0,0,0,1,1 if action!=1 else 0,x,y,0,0))

def scroll(writer,delta):
    writer.intent((6,0,0,0,0,0,0,0,0,0,delta,0))

def check_old_owner(root, observer, env):
    path = root / 'old-bidi.sock'
    frame = observer.frame
    trailer_size = 4 + frame.rows + 3 * frame.columns * frame.rows
    data = bytearray(os.pread(frame.fd, frame.size - trailer_size, 0))
    struct.pack_into('<II', data, 8, 1, len(data))
    old_fd = os.memfd_create('legacy-frame', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    errors = []
    try:
        os.write(old_fd, data)
        fcntl.fcntl(old_fd, fcntl.F_ADD_SEALS, SEALS)
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
            server.bind(str(path))
            os.chmod(path, 0o600)
            server.listen(2)
            server.settimeout(10)

            def serve():
                try:
                    for fd in (old_fd, old_fd, frame.fd):
                        connection, _ = server.accept()
                        with connection:
                            request = HEADER.unpack(connection.recv(HEADER.size))
                            reply = list(observer.latest_words)
                            reply[0], reply[9], reply[21] = request[0], HELLO, 0
                            reply[18] &= ~(1 << 11)
                            reply[1], reply[6] = frame.revision, os.fstat(fd).st_size
                            connection.sendmsg([HEADER.pack(*reply)], [(socket.SOL_SOCKET,
                                                socket.SCM_RIGHTS, array('i', [fd]))])
                except BaseException as error:
                    errors.append(error)

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                with FrameSource(root, 'old-bidi') as source:
                    assert source.frame.size == len(data)
                subprocess.run([env['BATTY_BASH'], '--noprofile', '--norc', '-ec',
                                'enable -f "$PWD/build/batty.so" batty; '
                                'batty attach -h h --headless --observe -- old-bidi'],
                               cwd=ROOT, env=env, check=True, timeout=10)
                try:
                    FrameSource(root, 'old-bidi')
                except RuntimeError as error:
                    assert 'metadata disagrees' in str(error)
                else:
                    raise AssertionError('Accepted paragraph frame from a row-only owner')
            finally:
                thread.join(timeout=11)
                assert not thread.is_alive() and not errors, errors
    finally:
        os.close(old_fd)
        path.unlink(missing_ok=True)

root=Path(os.environ['BATTY_TEST_SESSION_DIR'])
for policy in ('ltr','auto','rtl','force_ltr'):
    name='bidi-'+policy
    env=os.environ|{'BATTY_CONFIG':'/dev/null','BATTY_BIDI':policy}
    owner=subprocess.Popen([str(ROOT/'batty'),'--headless','--cols','4','--rows','2',
                            '--session',name,'--session-dir',str(root),'--',sys.executable,'-u','-c',child],
                           cwd=ROOT,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline=time.monotonic()+10
        while not (root/(name+'.sock')).exists():
            assert owner.poll() is None and time.monotonic()<deadline
            time.sleep(.02)
        # Reject a pre-paragraph client before consuming an observer/controller slot.
        with _connect_owner(root,name) as old:
            words=list(HEADER.unpack(packet(1,HELLO,flags=2)));words[18]=0
            old.sendall(HEADER.pack(*words))
            try: receive(old,1,HELLO)
            except OSError as error: assert error.errno==errno.EPROTONOSUPPORT
            else: raise AssertionError('legacy peer accepted incompatible selection geometry')
        with FrameSource(root,name) as observer, InputSource(root,name) as writer:
            wait(observer,lambda v:'READY' in ''.join(v[4]))
            if policy=='ltr': check_old_owner(root,observer,env)
            cw,ch=observer.frame.cell_width,observer.frame.cell_height
            writer.send(b'w')
            state=wait(observer,lambda v:'אבגד..הx'==''.join(v[4]))
            assert state[2][0]&1 and state[2][1]&2, state
            expected=[0,1,2,3] if policy=='force_ltr' else [2,1,0,3]
            if policy=='rtl' or policy=='auto': expected=[3,2,1,0]  # paragraph base from first Hebrew
            assert state[0][1]==expected, state
            assert state[3]=={'ltr':0,'rtl':1,'auto':2,'force_ltr':3}[policy]
            visual=state[0][1][2]
            pointer(writer,0,visual*cw+cw//2,ch+ch//2)
            pointer(writer,1,visual*cw+cw//2,ch+ch//2)
            assert writer.text(selection=True).decode()=='ה'
            assert writer.text(flags=16).decode().replace('\n','').startswith('אבגד..הx')
            # Reflow must rebuild the authoritative map, not reuse four-column maps.
            pointer(writer,0,visual*cw+cw//2,ch+ch//2)
            writer.resize(8,2,cw,ch)
            state=wait(observer,lambda v:observer.frame.columns==8 and 'אבגד..הx' in ''.join(v[4]))
            end_index=next(i for i,t in enumerate(state[4]) if t=='ג')
            end_row,end_col=divmod(end_index,8)
            end_visual=state[0][end_row][end_col]
            pointer(writer,2,end_visual*cw+cw//2,end_row*ch+ch//2)
            pointer(writer,1,end_visual*cw+cw//2,end_row*ch+ch//2)
            assert writer.text(selection=True).decode()=='גד..ה', 'tracked bidi anchor did not survive resize'
            row=next(i//8 for i,t in enumerate(state[4]) if t=='ה')
            logical=next(i%8 for i,t in enumerate(state[4]) if t=='ה')
            visual=state[0][row][logical]
            pointer(writer,0,visual*cw+cw//2,row*ch+ch//2);pointer(writer,1,visual*cw+cw//2,row*ch+ch//2)
            assert writer.text(selection=True).decode()=='ה'
            writer.resize(4,2,cw,ch);writer.send(b's')
            state=wait(observer,lambda v:''.join(v[4]).startswith('..הxend'))
            assert state[2][0]&2, 'viewport lost its offscreen paragraph prefix'
            assert state[0][0]==expected, state
            visual=state[0][0][2]
            pointer(writer,0,visual*cw+cw//2,ch//2)
            # Drag above the viewport, let the owner's timer move the viewport,
            # then release on the now-visible first paragraph row.
            pointer(writer,2,visual*cw+cw//2,-ch)
            state=wait(observer,lambda v:''.join(v[4]).startswith('אבגד..הx'))
            pointer(writer,1,visual*cw+cw//2,ch//2)
            selected=writer.text(selection=True).decode()
            assert 'ה' in selected and any(c in selected for c in 'אבגד'), selected
            scroll(writer,1)
            state=wait(observer,lambda v:''.join(v[4]).startswith('..הxend'))
            assert state[0][0]==expected
            if policy=='auto':
                writer.send(b'c')
                wait(observer,lambda v:''.join(v[4])=='????ABCD')
                scroll(writer,-1)
                state=wait(observer,lambda v:''.join(v[4])=='....????')
                assert state[0][0]==[0,1,2,3]
                writer.send(b'u')
                state=wait(observer,lambda v:''.join(v[4])=='....????' and v[0][0]==[3,2,1,0])
                assert state[0][1]==[3,2,1,0], 'offscreen edit did not invalidate paragraph context'
            if policy=='ltr':
                writer.send(b'h')
                state=wait(observer,lambda v:''.join(v[4])=='אבגד..הx')
                assert not state[2][0]&1 and state[0][1]==[0,1,2,3],state
        print('PASS persistent paragraph',policy,'wrap/offscreen context, copy, reflow, autoscroll and capability rejection')
    finally:
        owner.terminate()
        try: owner.communicate(timeout=5)
        except subprocess.TimeoutExpired: owner.kill();owner.communicate(timeout=3)
        subprocess.run([str(ROOT/'batty'),'--terminate',name,'--session-dir',str(root)],
                       cwd=ROOT,env=env,capture_output=True,timeout=8,check=True)
