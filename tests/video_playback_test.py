#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Real mpv Kitty video pixels and audio routed to an isolated Pulse sink."""
from contextlib import contextmanager
import array
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from Xlib import X, display
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
@contextmanager
def private_audio_server(base):
    socket = base / 'pulse.sock'
    cookie = base / 'cookie'
    cookie.write_bytes(os.urandom(256))
    cookie.chmod(0o600)
    environment = os.environ | {
        'HOME': str(base), 'XDG_RUNTIME_DIR': str(base), 'PULSE_COOKIE': str(cookie),
        'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + str(base / 'unused-bus'),
        'PULSE_RUNTIME_PATH': str(base / 'pulse'), 'PULSE_SERVER': 'unix:' + str(socket),
    }
    with (base / 'pulse.log').open('w+') as log:
        server = subprocess.Popen(['pulseaudio', '-n', '--daemonize=no', '--use-pid-file=no',
                                   '--exit-idle-time=-1', '--log-target=stderr',
                                   '-L', 'module-null-sink sink_name=btvideo',
                                   '-L', f'module-native-protocol-unix socket={socket} auth-cookie={cookie}'],
                                  env=environment, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 8
            while not socket.exists():
                if server.poll() is not None or time.monotonic() > deadline:
                    log.seek(0)
                    raise RuntimeError('Private PulseAudio startup failed: ' + log.read())
                time.sleep(.02)
            yield environment
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


with tempfile.TemporaryDirectory(prefix='bt-video-') as temporary, private_audio_server(Path(temporary)) as pulse:
    base = Path(temporary)
    clip = base/'clip.mkv'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=red:s=320x180:r=15',
                    '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','4',
                    '-c:v','mpeg4','-c:a','pcm_s16le',str(clip)],check=True,timeout=15)
    sink = 'btvideo'
    recording = (base/'audio.pcm').open('wb')
    capture = subprocess.Popen(['parec','--device='+sink+'.monitor','--format=s16le',
                                '--rate=16000','--channels=1','--raw'],stdout=recording,stderr=subprocess.PIPE,env=pulse)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('BATTY_', 'KILIX', 'KITTY', 'GPU_TERMINAL'))}
    env.update(BATTY_OFFLINE='1', BUILD_JOBS='2', XDG_STATE_HOME=str(base/'state'),
               BATTY_KILIX_STORAGE_HOME=str(base/'storage'), PULSE_SERVER=pulse['PULSE_SERVER'], PULSE_SINK=sink,
               PULSE_COOKIE=pulse['PULSE_COOKIE'],
               GPU_TERMINAL_SETTINGS_FILE=str(base/'settings'), BATTY_KILIX_AUTO_RECOVER='0',
               BATTY_TRANSCRIPT_ENABLED='0')
    result = base/'result.json'
    child = base/'client.py'
    child.write_text('import json,subprocess,sys\nfrom pathlib import Path\n'
                     'p=subprocess.run([sys.argv[1],"video",sys.argv[2]],stderr=subprocess.PIPE)\n'
                     'Path(sys.argv[3]).write_text(json.dumps({"exit":p.returncode,"stderr":p.stderr[-4096:].decode(errors="replace")}))\n')
    log = (base/'host.log').open('w+')
    host = None
    server = None
    try:
        host = subprocess.Popen([str(ROOT/'kilix'),'--ephemeral','--width','640','--height','480',
                                 '--initial-title','Batty-video-check','--',sys.executable,str(child),
                                 str(ROOT/'kilix'),str(clip),str(result)],env=env,stdout=log,stderr=log)
        server = display.Display()
        screen = server.screen()
        red = 0
        deadline = time.monotonic()+20
        while time.monotonic()<deadline and host.poll() is None:
            frame = screen.root.get_image(0,0,screen.width_in_pixels,screen.height_in_pixels,X.ZPixmap,0xffffffff)
            pixels = Image.frombytes('RGB',(screen.width_in_pixels,screen.height_in_pixels),frame.data,'raw','BGRX')
            red = max(red,sum(1 for r,g,b in pixels.resize((160,100)).getdata() if r>160 and g<70 and b<70))
            if result.exists(): break
            time.sleep(.1)
        host.wait(timeout=10)
        log.flush()
        assert result.exists(), (host.returncode,(base/'host.log').read_text())
        outcome = json.loads(result.read_text())
        assert outcome['exit'] == 0, outcome
        assert red>500, ('real Kitty video rectangle not observed',red,(base/'host.log').read_text())
    finally:
        if host and host.poll() is None:
            host.terminate()
            try: host.wait(timeout=5)
            except subprocess.TimeoutExpired: host.kill();host.wait()
        if server: server.close()
        capture.terminate();capture.wait(timeout=5)
        recording.close();log.close()
    samples = array.array('h',(base/'audio.pcm').read_bytes())
    assert len(samples)>16000
    rms = math.sqrt(sum(v*v for v in samples)/len(samples))/32768
    assert rms>.015, ('real mpv audio not observed',rms)
    print(f'PASS real kilix-mpv video (red samples={red}), isolated sink audio (RMS={rms:.4f}), clean exit')
