#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kitty command interoperability against live local and persistent PTYs."""
import json
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from control import LIMIT, request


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

        def panes():
            return {p['id']: p for p in request(path, 'list')['panes']}

        def info(pane):
            return request(path, 'info', pane)['panes'][0]

        # Kitty points convert through display DPI; relative changes retain
        # fractions, and zero restores the configured pixel size.
        initial_font = request(path, 'checkpoint')['appearance']['font_size']
        kitten('set-font-size', '12')
        point_font = request(path, 'checkpoint')['appearance']['font_size']
        assert point_font != 12, point_font  # Xvfb has approximately 96 DPI.
        kitten('set-font-size', '*1.5')
        assert abs(request(path, 'checkpoint')['appearance']['font_size'] - point_font * 1.5) <= 1
        kitten('set-font-size', '/1.5')
        assert request(path, 'checkpoint')['appearance']['font_size'] == point_font
        kitten('set-font-size', '+0.25')
        kitten('set-font-size', '--', '-0.25')
        assert request(path, 'checkpoint')['appearance']['font_size'] == point_font
        kitten('set-font-size', '+0.000125')
        kitten('set-font-size', '--', '-0.000125')
        assert request(path, 'checkpoint')['appearance']['font_size'] == point_font
        for size in ('nan', 'inf', '1000', '1.0001'):
            kitten('set-font-size', size, success=False)
            assert request(path, 'checkpoint')['appearance']['font_size'] == point_font
        for reset in ('0', '+0', '-0', '*0', '/0'):
            kitten('set-font-size', '12')
            kitten('set-font-size', '--', reset)
            assert request(path, 'checkpoint')['appearance']['font_size'] == initial_font
        kitten('set-font-size', '--all', '12.25')
        assert abs(request(path, 'checkpoint')['appearance']['font_points'] - 12.25) < .001
        kitten('set-font-size', '--all', '0')
        assert 'read-only' in kitten('set-font-size', '12.5', endpoint=str(private / 'ro.sock'), success=False)
        print('PASS Kitty point fonts and reset', flush=True)
        # Exercise page insertion with a gap left by a closed tab. Native
        # allocation reuses that gap, so merely appending/moving once is wrong.
        def ordered_tabs():
            listing = request(path, 'list')['panes']
            return list(dict.fromkeys(p['tab'] for p in sorted(listing, key=lambda p: p['page_index'])))
        for location in ('first', 'last', 'before', 'after', 'neighbor', 'default'):
            kitten('focus-window', '-m', f'id:{first}')
            old = ordered_tabs()
            source_tab = panes()[first]['tab']
            created = int(kitten('launch', '--type=tab', '--location=' + location, '--', '/bin/cat'))
            created_tab = panes()[created]['tab']
            expected = old.copy()
            position = (0 if location == 'first' else len(old) if location in ('last', 'default')
                        else old.index(source_tab) + (location != 'before'))
            expected.insert(position, created_tab)
            assert ordered_tabs() == expected, (location, ordered_tabs(), expected)
            kitten('close-window', '-m', f'id:{created}')
        print('PASS Kitty tab placement', flush=True)
        placement = int(kitten('launch', '--type=tab', '--', '/bin/cat'))
        left = int(kitten('launch', f'--next-to=id:{placement}', '--location=before', '--', '/bin/cat'))
        right = int(kitten('launch', f'--next-to=id:{placement}', '--location=after', '--', '/bin/cat'))
        placement_tab = panes()[placement]['tab']
        def window_order():
            return [p['id'] for p in sorted(panes().values(), key=lambda p: p['pane_index'])
                    if p['tab'] == placement_tab]
        for layout_name in ('splits', 'stack', 'tall', 'grid'):
            kitten('goto-layout', '-m', f'id:{placement_tab}', layout_name)
            for location in ('first', 'last', 'before', 'after', 'neighbor'):
                kitten('focus-window', '-m', f'id:{placement}')
                old = window_order()
                inserted = int(kitten('launch', '--location=' + location, '--', '/bin/cat'))
                position = (0 if location == 'first' and layout_name != 'splits' else
                            len(old) if location == 'last' and layout_name != 'splits' else
                            old.index(placement) + (location not in ('before', 'first')))
                old.insert(position, inserted)
                assert window_order() == old, (layout_name, location, window_order(), old)
                matched = json.loads(kitten('ls', '-m', f'num:{position}'))
                assert matched[0]['tabs'][0]['windows'][0]['id'] == inserted
                kitten('close-window', '-m', f'id:{inserted}')
        kitten('close-tab', '-m', f'id:{placement_tab}')
        print('PASS Kitty window placement and num matching', flush=True)
        source = int(kitten('launch', '--type=tab', '--cwd', directory, '--title', 'source pane',
                            '--tab-title', 'source tab', '--', '/bin/cat'))
        kitten('focus-window', '-m', f'id:{first}')
        destination = int(kitten('launch', '--type=tab', '--source-window', f'id:{source}',
                                 '--cwd=current', '--title=current', '--tab-title=current', '--', '/bin/cat'))
        fallback = int(kitten('launch', '--next-to=id:0', '--', '/bin/cat'))
        assert panes()[fallback]['tab'] == panes()[destination]['tab']
        kitten('close-window', '-m', f'id:{fallback}')
        tab = json.loads(kitten('ls', '-m', f'id:{destination}'))[0]['tabs'][0]
        child = tab['windows'][0]
        assert (child['cwd'], child['title'], tab['title']) == (directory, 'source pane', 'source tab')
        assert child['env'] and child['env'] == json.loads(kitten('ls', '--all-env-vars', '-m',
            f'id:{destination}'))[0]['tabs'][0]['windows'][0]['env']
        kitten('close-window', '-m', f'id:{destination}')
        kitten('close-window', '-m', f'id:{source}')
        wrapped = 'abcdefghij' * 16
        kitten('send-text', '-m', f'id:{first}', wrapped + r'\n')
        until(lambda: wrapped in kitten('get-text', '-m', f'id:{first}'))

        for extent in ('last_cmd_output',
                       'first_cmd_output_on_screen', 'last_visited_cmd_output', 'last_non_empty_output'):
            assert kitten('get-text', '--extent=' + extent) == ''
        alternate_code = ('import sys;print("PRIMARY-HISTORY",flush=True);'
                          '[print("history-%d"%i) for i in range(90)];'
                          'print("PRIMARY-SCREEN",flush=True);'
                          'print("\\x1b[?47h\\x1b[2J\\x1b[HALTERNATE",flush=True);'
                          'input();print("\\x1b[?47l",end="",flush=True);input()')
        alternate = int(kitten('launch', '--type=tab', '--', sys.executable, '-u', '-c', alternate_code))
        until(lambda: 'ALTERNATE' in request(path, 'dump', alternate))
        assert 'PRIMARY-SCREEN' in kitten('get-text', '-m', f'id:{alternate}', '--extent=alternate')
        assert 'PRIMARY-HISTORY' not in kitten('get-text', '-m', f'id:{alternate}', '--extent=alternate')
        assert 'PRIMARY-HISTORY' in kitten('get-text', '-m', f'id:{alternate}', '--extent=alternate_scrollback')
        assert 'ALTERNATE' in kitten('get-text', '-m', f'id:{alternate}')
        request(path, 'send', alternate, b'\n')
        until(lambda: 'PRIMARY-SCREEN' in request(path, 'dump', alternate))
        assert 'ALTERNATE' in kitten('get-text', '-m', f'id:{alternate}', '--extent=alternate', '--ansi', '--add-cursor')
        assert 'PRIMARY-SCREEN' in kitten('get-text', '-m', f'id:{alternate}')
        kitten('close-window', '-m', f'id:{alternate}')
        print('Kitty semantics: point fonts, tab/window placement, inactive-buffer capture and explicit limits passed')
    finally:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        assert process.returncode in (0, -15), process.stderr.read()
