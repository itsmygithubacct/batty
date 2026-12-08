#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kitty command interoperability against live local and persistent PTYs."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import OPERATIONS, request


def until(function):
    deadline = time.monotonic() + 5
    while True:
        value = function()
        if value:
            return value
        assert time.monotonic() < deadline, 'PTY state deadline'
        time.sleep(.02)


with tempfile.TemporaryDirectory(prefix='bt-kitten-') as directory:
    private = Path(directory)
    (private / 'unsafe').mkdir(mode=0o755)
    (private / 'unsafe').chmod(0o755)
    path = str(private / 'rw.sock')
    env = os.environ | {'BATTY_CONTROL_TEST_DIR': directory, 'BATTY_CONTROL': path,
                        'KITTY_LISTEN_ON': 'batty', 'BATTY_TRANSCRIPT_ENABLED': '0'}
    process = subprocess.Popen([env['BATTY_BASH'], '--noprofile', '--norc', 'tests/control.bash'],
                               cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([process.stdout], [], [], 10)[0], 'Controller readiness deadline'
        first, _ = map(int, process.stdout.readline().split())

        def kitten(*arguments, endpoint=path, success=True, data=None):
            result = subprocess.run([str(ROOT / 'batty-kitten'), '@', '--to', 'unix:' + endpoint,
                                     '--password-file', str(private / 'unused-password'), *arguments],
                                    env=env, input=data, capture_output=True, text=True, timeout=8)
            assert (result.returncode == 0) == success, (arguments, result.stdout, result.stderr)
            return result.stdout if success else result.stderr

        assert OPERATIONS['guarded'] == 33 and OPERATIONS['scroll-prompt'] == 34
        capabilities = request(path, 'ping')['operations']
        assert 'guarded' in capabilities and 'scroll-prompt' in capabilities

        def panes():
            return {p['id']: p for p in request(path, 'list')['panes']}

        def info(pane):
            return request(path, 'info', pane)['panes'][0]

        # The first pane uses a local PTY. The launched child below uses a
        # persistent owner and must expose the same OSC capture semantics.
        request(path, 'send', first, b'\x1b]133;C\x07local output\x1b]133;D;0\x07\n')
        until(lambda: kitten('get-text', '-m', f'id:{first}', '--extent=last_cmd_output') == 'local output')

        from control import apply_layout
        from concurrent.futures import ThreadPoolExecutor
        producer = r"""
import os, sys, base64, time

def emit(s):
    # Every marker crosses read boundaries, including the two-byte terminator.
    for b in s.encode():
        os.write(1, bytes([b]))

def prompt(command):
    emit('\x1b]133;A\x07$ \x1b]133;B\x07' + command + '\r\n\x1b]133;C\x1b\\')

def end():
    emit('\x1b]133;D;0\x07\x1b]133;A\x07$ ')

emit('\x1b]1337;SetUserVar=role=' + base64.b64encode('builder café'.encode()).decode() + '\x07')
prompt('first')
emit('\x1b[31mFIRST-界\x1b[0m\r\n')
end()
for line in sys.stdin:
    if line.startswith('empty'):
        prompt('empty'); end()
    elif line.startswith('third'):
        prompt('third'); emit('THIRD-' + 'abcdefghij' * 8 + '\r\n'); end()
    elif line.startswith('bell'):
        emit('\x07BELL-DONE\r\n')
    elif line.startswith('unvar'):
        emit('\x1b]1337;SetUserVar=role\x07UNVAR-DONE\r\n')
    elif line.startswith('fake'):
        emit('\x1b]133;C\x18IGNORED\x1b_133;C\x1b\\')
        emit('FAKE-DONE\r\n')
"""
        child = int(kitten('launch', '--type=tab', '--', sys.executable, '-u', '-c', producer))
        until(lambda: 'FIRST-界' in request(path, 'dump', child))
        def capture(extent='last_cmd_output', *options):
            return kitten('get-text', '-m', f'id:{child}', '--extent=' + extent, *options)
        assert capture().strip() == 'FIRST-界', repr(capture())
        assert '\x1b[' in capture('last_cmd_output', '--ansi')
        assert capture('first_cmd_output_on_screen').strip() == 'FIRST-界'
        assert capture('last_visited_cmd_output') == ''
        metadata = json.loads(request(path, 'dump', child, b'\x80'))
        assert metadata['user_vars']['role'] == 'builder café', metadata
        matched = json.loads(kitten('ls', '-m', 'var:role="builder café"'))
        assert matched[0]['tabs'][0]['windows'][0]['id'] == child
        request(path, 'send', child, b'unvar\n')
        until(lambda: 'UNVAR-DONE' in request(path, 'dump', child))
        assert 'role' not in json.loads(request(path, 'dump', child, b'\x80'))['user_vars']
        request(path, 'send', child, b'empty\n')
        until(lambda: capture() == '')
        assert capture('last_non_empty_output').strip() == 'FIRST-界'
        print('PASS command markers, variables and empty-command boundaries', flush=True)
        request(path, 'send', child, b'third\n')
        until(lambda: 'THIRD-' in capture())
        before = 'THIRD-' + 'abcdefghij' * 8
        assert capture() == before
        kitten('resize-os-window', '--unit=pixels', '--width=440', '--height=500')
        until(lambda: panes()[child]['cols'] < 70)
        assert capture() == before
        request(path, 'send', child, b'fake\n')
        until(lambda: 'FAKE-DONE' in request(path, 'dump', child))
        assert capture() == before
        kitten('action', '-m', f'id:{child}', 'scroll_to_prompt', '-1')
        assert capture('last_visited_cmd_output') == before
        kitten('action', '-m', f'id:{child}', 'scroll_to_prompt', '-1')
        assert capture('last_visited_cmd_output') == ''
        kitten('action', '-m', f'id:{child}', 'scroll_to_prompt', '-1')
        assert capture('last_visited_cmd_output').strip() == 'FIRST-界'
        kitten('focus-window', '-m', f'id:{first}')
        recent = json.loads(kitten('ls', '--match-tab', 'recent:1'))
        assert any(p['id'] == child for w in recent for tab in w['tabs'] for p in tab['windows'])
        request(path, 'send', child, b'bell\n')
        until(lambda: json.loads(request(path, 'dump', child, b'\x80'))['needs_attention'])
        assert json.loads(kitten('ls', '-m', 'state:needs_attention'))[0]['tabs'][0]['windows'][0]['id'] == child
        kitten('focus-window', '-m', f'id:{child}')
        until(lambda: not json.loads(request(path, 'dump', child, b'\x80'))['needs_attention'])
        print('PASS command reflow, visited regions and attention transitions', flush=True)
        kitten('set-font-size', '12.375')
        checkpoint = request(path, 'checkpoint')
        assert checkpoint['layout_format'] == 'BWL3'
        kitten('set-font-size', '+1')
        apply_layout(path, checkpoint['layout_hex'], [(p['id'], p['id']) for p in checkpoint['panes']])
        assert request(path, 'checkpoint')['appearance']['font_points'] == 12.375
        kitten('set-font-size', '+0.125')
        assert request(path, 'checkpoint')['appearance']['font_points'] == 12.5
        kitten('resize-os-window', '--unit=pixels', '--width=1000', '--height=700')
        # Independent clients compete at the same insertion point. Every
        # completed launch includes its title, placement and focus restoration.
        kitten('focus-window', '-m', f'id:{first}')
        source_tab = panes()[first]['tab']
        def concurrent_launch(i):
            return int(kitten('launch', '--type=tab', '--match', f'id:{source_tab}', '--location=before',
                              '--keep-focus', '--title', 'atomic-' + str(i), '--', '/bin/cat'))
        with ThreadPoolExecutor(max_workers=4) as pool:
            created = list(pool.map(concurrent_launch, range(4)))
        state = panes()
        assert state[first]['active']
        assert all(state[p]['page_index'] < state[first]['page_index'] for p in created)
        assert {info(p)['title'] for p in created} == {'atomic-' + str(i) for i in range(4)}
        for p in created:
            kitten('close-window', '-m', f'id:{p}')
        kitten('close-window', '-m', f'id:{child}')
        print('Kitty round two: command regions, variables, attention, prompt visits, reflow, fractional restore and concurrent insertion passed')
    finally:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        assert process.returncode in (0, -15), process.stderr.read()
