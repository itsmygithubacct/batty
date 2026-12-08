#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Opt-in labwc integration on two private Xvfb-backed Wayland outputs."""
import argparse
import json
import os
from pathlib import Path
import select
import signal
import struct
import subprocess
import sys
import tempfile
import time
from Xlib import X, XK, display
from Xlib.ext import xtest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import request


def wait_for(check, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.03)
    raise AssertionError('Compositor condition deadline')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compositor-root', type=Path, required=True, help='Private extracted labwc package root')
    parser.add_argument('--output-tool', type=Path, required=True, help='wlr-randr executable')
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    processes = []
    logs = []
    host = None
    with tempfile.TemporaryDirectory(prefix='bt-compositor-') as directory:
        private = Path(directory)
        for name in ('runtime', 'config/labwc', 'cache', 'state'):
            (private / name).mkdir(parents=True, mode=0o700)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('BATTY', 'KILIX', 'GPU_TERMINAL', 'KITTY'))} | {'XDG_RUNTIME_DIR': str(private / 'runtime'),
                            'XDG_CONFIG_HOME': str(private / 'config'), 'XDG_CACHE_HOME': str(private / 'cache'),
                            'XDG_STATE_HOME': str(private / 'state'), 'XDG_DATA_HOME': str(private / 'data'),
                            'BATTY_OFFLINE': '1', 'BUILD_JOBS': '2', 'BATTY_CONFIG': '/dev/null',
                            'BATTY_KILIX_CONFIG': '/dev/null', 'BATTY_KILIX_AUTO_RECOVER': '0',
                            'BATTY_CONTROL_DIR': str(private / 'registry'), 'BATTY_SESSION_DIR': str(private / 'sessions'),
                            'BATTY_KILIX_STORAGE_HOME': str(private / 'storage'),
                            'GPU_TERMINAL_SETTINGS_FILE': str(private / 'settings'),
                            'BATTY_TRANSCRIPT_ENABLED': '0', 'BATTY_TRANSCRIPT_MAINTENANCE': '0',
                            'LIBGL_ALWAYS_SOFTWARE': '1', 'NO_AT_BRIDGE': '1',
                            'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + str(private / 'no-bus')}
        for name in ('BATTY_CONTROL', 'BATTY_KILIX_RECOVERY_DIR', 'WAYLAND_DISPLAY', 'DISPLAY', 'LD_PRELOAD'):
            env.pop(name, None)
        (private / 'settings').write_text('KILIX_TRANSCRIPT=off\n')
        config = private / 'config/labwc/rc.xml'
        config.write_text('''<labwc_config><core><xwayland>no</xwayland></core>
<keyboard><keybind key="F8"><action name="MoveToOutput" output="X11-2"/></keybind>
<keybind key="F7"><action name="MoveToOutput" output="X11-1"/></keybind>
<keybind key="F6"><action name="Unfocus"/></keybind></keyboard></labwc_config>''')

        def launch(command, environment, name, **kwargs):
            log = (args.evidence / (name + '.log')).open('w')
            logs.append(log)
            process = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=log, stderr=log,
                                       start_new_session=True, **kwargs)
            processes.append(process)
            return process

        try:
            read_fd, write_fd = os.pipe()
            launch(['Xvfb', '-displayfd', str(write_fd), '-screen', '0', '3840x1200x24', '-noreset', '-nolisten', 'tcp'],
                   env, 'xvfb', pass_fds=(write_fd,))
            os.close(write_fd)
            with os.fdopen(read_fd, 'rb') as pipe:
                assert select.select([pipe], [], [], 10)[0]
                number = pipe.readline(128).decode().strip()
            assert number.isdigit()
            env['DISPLAY'] = ':' + number
            lib = args.compositor_root / 'usr/lib/x86_64-linux-gnu'
            compositor = launch([str(args.compositor_root / 'usr/bin/labwc'), '-C', str(config.parent), '-d'],
                                env | {'LD_LIBRARY_PATH': str(lib), 'WLR_BACKENDS': 'x11', 'WLR_X11_OUTPUTS': '2', 'WLR_XWAYLAND': str(args.compositor_root / 'usr/bin/Xwayland')}, 'labwc')
            sock = wait_for(lambda: next((p for p in (private / 'runtime').glob('wayland-*') if p.is_socket()), None))
            env.update(WAYLAND_DISPLAY=sock.name, SDL_VIDEODRIVER='wayland', XDG_SESSION_TYPE='wayland')

            def output(*arguments):
                p = subprocess.run([str(args.output_tool), *arguments], env=env, cwd=ROOT,
                                   capture_output=True, text=True, timeout=5)
                assert p.returncode == 0, p.stderr
                return p.stdout

            initial_outputs = output()
            output('--output', 'X11-1', '--scale', '1', '--pos', '0,0', '--output', 'X11-2', '--scale', '1.5', '--pos', '1280,0')
            frontend = launch([str(ROOT / 'batty'), '--workspace', '--ephemeral', '--width', '640', '--height', '400', '--', '/bin/cat'], env, 'batty')
            endpoint = str(wait_for(lambda: next((private / 'registry').glob('*/control.sock'), None)))
            pane = request(endpoint, 'list')['panes'][0]['id']

            def info():
                return request(endpoint, 'info', pane)['panes'][0]

            def geometry():
                return request(endpoint, 'geometry', pane)

            host = display.Display(env['DISPLAY'])
            windows = wait_for(lambda: [w for w in host.screen().root.query_tree().children
                                       if w.get_attributes().map_state == X.IsViewable and w.get_geometry().width >= 600])
            windows[0].set_input_focus(X.RevertToParent, X.CurrentTime)
            host.sync()

            def key(name):
                code = host.keysym_to_keycode(XK.string_to_keysym(name))
                assert code
                xtest.fake_input(host, X.KeyPress, code)
                xtest.fake_input(host, X.KeyRelease, code)
                host.sync()

            wait_for(lambda: info()['os_window_focused'])
            key('F7')
            wait_for(lambda: geometry()['framebuffer_size'] == [640, 400])
            snapshots = {'initial': {'info': info(), 'geometry': geometry()}}
            request(endpoint, 'os-window', payload=struct.pack('<BII', 5, 720, 440))
            wait_for(lambda: (info()['os_window_width'], info()['os_window_height']) == (720, 440))
            request(endpoint, 'os-window', payload=struct.pack('<BII', 1, 0, 0))
            wait_for(lambda: info()['os_window_fullscreen'] and info()['os_window_width'] > 720 and info()['os_window_height'] > 440)
            snapshots['fullscreen'] = {'info': info(), 'geometry': geometry()}
            request(endpoint, 'os-window', payload=struct.pack('<BII', 2, 0, 0))
            wait_for(lambda: not info()['os_window_fullscreen'] and (info()['os_window_width'], info()['os_window_height']) == (720, 440))
            key('F8')
            # Fractional scaling changes drawable geometry after output migration.
            wait_for(lambda: geometry()['framebuffer_size'] == [1080, 660])
            snapshots['fractional'] = {'info': info(), 'geometry': geometry()}
            key('F7')
            wait_for(lambda: geometry()['framebuffer_size'] == [720, 440])
            snapshots['returned'] = {'info': info(), 'geometry': geometry()}
            assert snapshots['fractional']['geometry']['cell_size'][1] > snapshots['returned']['geometry']['cell_size'][1]
            assert snapshots['fractional']['geometry']['screen_origin'] is None
            key('F6')
            wait_for(lambda: not info()['os_window_focused'])
            snapshots['unfocused'] = info()
            request(endpoint, 'send', pane, b'MIGRATION-ALIVE\n')
            wait_for(lambda: 'MIGRATION-ALIVE' in request(endpoint, 'dump', pane))
            # The explicit workspace launcher must retain page/split semantics
            # on a normal Wayland compositor, including after output migration.
            right = request(endpoint, 'launch', pane, b'\x01/bin/cat\0')['id']
            page = request(endpoint, 'launch', 0, b'\x01/bin/cat\0')['id']
            panes = {p['id']: p for p in request(endpoint, 'list')['panes']}
            assert len(panes) == 3 and panes[pane]['tab'] == panes[right]['tab']
            assert panes[page]['tab'] != panes[pane]['tab'] and panes[page]['active']
            request(endpoint, 'focus', right)
            request(endpoint, 'paste', right, 'WAYLAND-SPLIT Ω 中\n'.encode())
            wait_for(lambda: 'WAYLAND-SPLIT Ω 中' in request(endpoint, 'dump', right))
            assert 'WAYLAND-SPLIT' not in request(endpoint, 'dump', pane)
            snapshots['pages_and_splits'] = list(panes.values())
            request(endpoint, 'close', page)
            request(endpoint, 'close', right)
            assert [p['id'] for p in request(endpoint, 'list')['panes']] == [pane]
            frontend.send_signal(signal.SIGTERM)
            assert frontend.wait(timeout=5) == 143
            assert compositor.poll() is None
            (args.evidence / 'result.json').write_text(json.dumps({'passed': True, 'outputs_before': initial_outputs,
                 'outputs_after': output(), 'snapshots': snapshots}, indent=2) + '\n')
            print('PASS private Wayland normal resize/fullscreen/focus and fractional output migration')
        finally:
            if host:
                host.close()
            for process in reversed(processes):
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=5)
            for log in logs:
                log.close()


if __name__ == '__main__':
    main()
