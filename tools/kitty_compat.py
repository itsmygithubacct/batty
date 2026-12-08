#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kitty remote commands backed by Batty's private workspace API."""
import argparse
import codecs
import fcntl
import tempfile
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
from unix_socket import address as socket_address
import stat
import struct
import subprocess
import sys
import time

from control import LIMIT, request
from control_paths import frontend_endpoints, private, resolve_endpoint
from kilix_remote import ROOT, launch_command, self_pane
from local_process import process_info, process_owner, process_stat

OS_WINDOW_ACTIONS = ('toggle-fullscreen', 'fullscreen', 'normal', 'maximize', 'minimize', 'resize',
                     'toggle-maximized', 'hide', 'show', 'toggle-visibility')
LAYOUTS = ('splits', 'stack', 'tall', 'grid')
LOCATIONS = {'vsplit-before': 0, 'vsplit': 1, 'hsplit-before': 2, 'hsplit': 3,
             'before': 0, 'after': 1, 'first': 0, 'last': 1, 'neighbor': 1,
             'default': 1, 'split': 1}


def compat_group(endpoint):
    path = Path(endpoint)
    if path.name != 'control.sock' or not re.fullmatch(r'front-[A-Za-z0-9]{8}', path.parent.name):
        return None
    try:
        private(path.parent, True)
        private(path, False)
        fd = os.open(path.parent / 'compat-group', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return None
            value = stream.read(34)
        return value.decode().strip() if re.fullmatch(b'[a-f0-9]{32}\n', value) else None
    except (OSError, ValueError):
        return None


def pane_listing(endpoint):
    try:
        return request(endpoint, 'list', payload=b'\x01')['panes']
    except RuntimeError as error:
        # Older frontends omit titles. Large workspaces can also exceed the
        # packet limit once titles are included, so fetch details individually.
        if str(error) not in ('Malformed control request', 'Pane listing exceeds control limit'):
            raise
        return request(endpoint, 'list')['panes']


class Workspace:
    def __init__(self, path):
        self.path = path
        self.panes = pane_listing(path)
        for pane in self.panes:
            pane['_endpoint'] = path
        self.group = compat_group(path)
        if self.group:
            policy = request(path, 'ping')
            if policy.get('read_only') or policy.get('scope_pane'):
                self.group = None
        if self.group:
            for _, endpoint, _ in frontend_endpoints(Path(path).parent.parent):
                if endpoint == path or compat_group(endpoint) != self.group:
                    continue
                policy = request(endpoint, 'ping')
                if policy.get('read_only') or policy.get('scope_pane'):
                    continue
                panes = pane_listing(endpoint)
                for pane in panes:
                    pane['_endpoint'] = endpoint
                self.panes.extend(panes)
        try:
            self.own = self_pane(self.panes)['id']
        except ValueError:
            self.own = None
        for pane in self.panes:
            if 'title' not in pane:
                pane.update(request(pane['_endpoint'], 'info', pane['id'])['panes'][0])

    @staticmethod
    def load_process(pane):
        if '_process' in pane:
            return
        owner = process_owner(pane) if pane['exit_status'] is None else 0
        pane['_process'] = process_info(pane['pid'], owner)
        pane['_foreground'] = []
        if owner:
            try:
                foreground = process_stat(pane['pid'])[1]
                if foreground > 0:
                    info = pane['_process'] if foreground == pane['pid'] else process_info(foreground, owner)
                    if info['cmdline']:
                        pane['_foreground'] = [{k: v for k, v in info.items() if k != 'env'}]
            except (OSError, ValueError, IndexError):
                pass

    def active(self, own=False):
        matches = [p for p in self.panes if p['id'] == self.own] if own else [p for p in self.panes if p['active'] and p['os_window_focused']]
        if not own and not matches:
            matches = [p for p in self.panes if p['active'] and p['_endpoint'] == self.path]
        if not own and not matches and len(self.panes) == 1:
            matches = self.panes
        if len(matches) != 1:
            raise ValueError('Cannot identify the calling pane' if own else 'No active pane')
        return matches[0]

    def call(self, operation, pane=0, payload=b''):
        endpoint = next((p['_endpoint'] for p in self.panes if p['id'] == pane), self.path)
        return request(endpoint, operation, pane, payload)

    def metadata(self, pane):
        if '_metadata' not in pane:
            pane['_metadata'] = json.loads(self.call('dump', pane['id'], b'\x80'))
        return pane['_metadata']

    def matching(self, expression, tabs=False):
        if expression == 'all':
            return list(self.panes)
        # Parentheses outside quotes are grammar, including without whitespace.
        # Preserve regex escapes except the four escapes used by Kitty's lexer.
        tokens, word = [], ''
        quoted = False
        i = 0
        while i < len(expression):
            c = expression[i]
            if c == '\\' and i + 1 < len(expression) and expression[i + 1] in '\\"()':
                word += expression[i + 1]
                i += 2
                continue
            if c == '"':
                quoted = not quoted
            elif not quoted and (c.isspace() or c in '()'):
                if c.isspace() and word.endswith(':') and expression[i + 1:].lstrip().startswith('"'):
                    i += 1
                    continue
                if word:
                    tokens.append(word)
                    word = ''
                if c in '()':
                    tokens.append(c)
            else:
                word += c
            i += 1
        if quoted:
            raise ValueError('Unclosed quote in match expression')
        if word:
            tokens.append(word)
        at = 0

        def term():
            result = atom()
            if tabs:
                identities = {self.panes[i]['tab'] for i in result}
                return {i for i, p in enumerate(self.panes) if p['tab'] in identities}
            return result

        def atom():
            nonlocal at
            if at == len(tokens):
                raise ValueError('Incomplete match expression')
            token = tokens[at]
            at += 1
            if token.lower() == 'not':
                return set(range(len(self.panes))) - term()
            if token == '(':
                result = disjunction()
                if at == len(tokens) or tokens[at] != ')':
                    raise ValueError('Missing closing parenthesis in match expression')
                at += 1
                return result
            field, separator, value = token.partition(':')
            field = field.lower()
            if not separator:
                raise ValueError('Matches require field:pattern')
            if field in ('id', 'pid', 'num', 'index', 'window_id'):
                if field in ('index', 'window_id') and not tabs:
                    raise ValueError(f'Unsupported window match field: {field}')
                if field == 'num' and tabs:
                    raise ValueError('Use index for tab positions')
                key = 'tab' if tabs and field != 'window_id' else 'id'
                if field in ('num', 'index'):
                    try:
                        number = int(value)
                    except ValueError:
                        return set()
                    active = self.active()
                    members = [p for p in self.panes if
                               (p['window'] == active['window'] if tabs else p['tab'] == active['tab'])]
                    members.sort(key=lambda p: p['page_index'] if tabs else p['pane_index'])
                    ids = list(dict.fromkeys(p[key] for p in members))
                    if not ids:
                        return set()
                    number = number % len(ids) if tabs else max(0, min(number, len(ids) - 1))
                    identity = ids[number]
                    return {i for i, p in enumerate(self.panes) if p[key] == identity}
                if field in ('id', 'window_id') and re.fullmatch(r'-[0-9]+', value) and int(value) < 0:
                    value = str(max((p[key] for p in self.panes), default=-1) + 1 + int(value))
                return {i for i, p in enumerate(self.panes)
                        if str(p['pid'] if field == 'pid' else p[key]) == value}
            if field == 'recent':
                number = int(value)
                active = self.active()
                members = [p for p in self.panes if
                           (p['window'] == active['window'] if tabs else p['tab'] == active['tab'])]
                members.sort(key=lambda p: p['tab_last_focus' if tabs else 'last_focus'], reverse=True)
                key = 'tab' if tabs else 'id'
                identities = list(dict.fromkeys(p[key] for p in members))
                current = active['tab'] if tabs else active['id']
                history = [identity for identity in identities if identity != current]
                if number <= 0:
                    identity = current
                elif history:
                    identity = history[min(number - 1, len(history) - 1)]
                else:
                    return set()
                return {i for i, p in enumerate(self.panes) if p[key] == identity}
            if field == 'neighbor':
                if tabs or value not in ('left', 'right', 'top', 'bottom'):
                    raise ValueError('Neighbor requires a window direction: left/right/top/bottom')
                neighbor = self.active()['neighbors'][('left', 'right', 'top', 'bottom').index(value)]
                return {i for i, p in enumerate(self.panes) if p['id'] == neighbor}
            if field == 'session':
                # Batty currently creates unnamed Kitty sessions. Persistent PTY
                # owner names are a different namespace and must not masquerade
                # as Kitty session-file names.
                return set(range(len(self.panes))) if value in ('.', '~') or re.search(value, '') else set()
            if field == 'state':
                if value not in ('active', 'focused', 'self', 'parent_active', 'parent_focused', 'focused_os_window', 'needs_attention', 'overlay_parent'):
                    raise ValueError('Unsupported state match')
                selected = set()
                for i, pane in enumerate(self.panes):
                    parent_active = any(p['active'] for p in self.panes if p['tab'] == pane['tab'])
                    focused_os = pane['os_window_focused']
                    if value == 'needs_attention':
                        match = self.metadata(pane)['needs_attention']
                    elif value == 'overlay_parent':
                        match = False  # No Batty pane is an overlay.
                    elif value == 'self':
                        match = pane['id'] == self.own
                    elif value == 'focused_os_window':
                        match = focused_os
                    elif value.startswith('parent_'):
                        match = focused_os if tabs else parent_active and (focused_os or value == 'parent_active')
                    elif tabs:
                        match = parent_active and (focused_os or value == 'active')
                    else:
                        match = pane['tab_active'] if value == 'active' else pane['active'] and focused_os
                    if match:
                        selected.add(i)
                return selected
            if field in ('cwd', 'env', 'cmdline'):
                for pane in self.panes:
                    self.load_process(pane)
            if field in ('env', 'var'):
                name, equals, pattern = value.partition('=')
                name_regex = re.compile(name)
                regex = re.compile(pattern) if equals else None
                return {i for i, p in enumerate(self.panes) if any(
                    name_regex.search(k) and (regex is None or regex.search(v))
                    for k, v in (p['_process']['env'] if field == 'env' else self.metadata(p)['user_vars']).items())}
            if field not in ('title', 'window_title', 'cwd', 'cmdline') or (field == 'window_title' and not tabs):
                raise ValueError(f'Unsupported match field: {field}')
            regex = re.compile(value)
            def values(p):
                if field == 'title':
                    if tabs:
                        p = next((q for q in self.panes if q['tab'] == p['tab'] and q['tab_active']), p)
                    return [(p['page_title'] or p['title']) if tabs else p['title']]
                if field == 'window_title':
                    return [p['title']]
                if field == 'cwd':
                    foreground = p['_foreground']
                    return [(foreground[0]['cwd'] if foreground else '') or p['_process']['cwd']]
                return p['_process']['cmdline']
            return {i for i, p in enumerate(self.panes) if any(regex.search(v) for v in values(p))}

        def conjunction():
            nonlocal at
            result = term()
            while at < len(tokens) and tokens[at].lower() not in ('or', ')'):
                if tokens[at].lower() == 'and':
                    at += 1
                result &= term()
            return result

        def disjunction():
            nonlocal at
            result = conjunction()
            while at < len(tokens) and tokens[at].lower() == 'or':
                at += 1
                result |= conjunction()
            return result

        selected = disjunction()
        if at != len(tokens):
            raise ValueError('Expected and/or between terms; quote patterns containing spaces')
        if tabs and not selected and not any(
                token.partition(':')[0].lower() in ('index', 'window_id', 'window_title') for token in tokens):
            identities = {p['tab'] for p in self.matching(expression)}
            return [p for p in self.panes if p['tab'] in identities]
        return [p for i, p in enumerate(self.panes) if i in selected]

    def targets(self, args, tabs=False):
        expression = getattr(args, 'match', None)
        tab_match = getattr(args, 'match_tab', None)
        if getattr(args, 'all', False):
            panes = self.panes
        elif expression or tab_match:
            panes = self.matching(expression, tabs) if expression else []
            if expression and not panes and not getattr(args, 'ignore_no_match', False):
                raise ValueError('No matching windows or tabs')
            if tab_match:
                panes = self.matching(tab_match, True)
        else:
            panes = [self.active(getattr(args, 'self', False))]
        if tabs:
            tab_ids = {p['tab'] for p in panes}
            panes = [p for p in self.panes if p['tab'] in tab_ids]
        if not panes and not getattr(args, 'ignore_no_match', False):
            raise ValueError('No matching windows or tabs')
        if getattr(args, 'exclude_active', False):
            active_id = self.active()['id']
            panes = [p for p in panes if p['id'] != active_id]
        return panes

    def listing(self, panes):
        windows_by_id = {}
        for tab_id in dict.fromkeys(p['tab'] for p in sorted(panes, key=lambda p: p['page_index'])):
            members = sorted((p for p in panes if p['tab'] == tab_id), key=lambda p: p['pane_index'])
            selected = next((p for p in self.panes if p['tab'] == tab_id and p['tab_active']), members[0])
            windows = []
            for pane in members:
                self.load_process(pane)
                proc = pane['_process']
                windows.append(dict(proc, id=pane['id'], title=pane['title'],
                                    user_vars=self.metadata(pane)['user_vars'],
                                    needs_attention=self.metadata(pane)['needs_attention'],
                                    is_focused=pane['active'] and pane['os_window_focused'], is_self=pane['id'] == self.own,
                                    columns=pane['cols'], lines=pane['rows'],
                                    foreground_processes=pane['_foreground'],
                                    is_active=pane['tab_active']))
            groups = {}
            for member in members:
                slot = member.get('overlay_parent', member['id'])
                groups.setdefault(slot, []).append(member['id'])
            os_window = windows_by_id.setdefault(selected['window'], {
                'id': selected['window'], 'pid': selected['window'] >> 24,
                'is_focused': selected['os_window_focused'], 'tabs': [],
                'batty_control': selected['_endpoint'], 'batty_group': self.group})
            os_window['tabs'].append({'id': tab_id, 'title': selected['page_title'] or selected['title'],
                         'is_active': any(p['active'] for p in self.panes if p['tab'] == tab_id),
                         'is_focused': any(p['active'] and p['os_window_focused'] for p in self.panes if p['tab'] == tab_id),
                         'layout': selected['layout'], 'windows': windows,
                         'layout_state': {'all_windows': {'window_groups': [
                             {'id': slot, 'window_ids': sorted(ids, key=lambda i: i != slot)}
                             for slot, ids in groups.items()]}}})
        return list(windows_by_id.values())


def title(value):
    if len(value.encode()) > 255 or any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xd800 <= ord(c) <= 0xdfff for c in value):
        raise ValueError('Titles must be printable UTF-8 of at most 255 bytes')
    return value


def decode_text(value):
    # Decode escape tokens individually to preserve literal Unicode.
    return re.sub(r'\\(?:U[0-9a-fA-F]{8}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[0-7]{1,3}|.)',
                  lambda m: codecs.decode(m[0], 'unicode_escape') if m[0][1] in
                  '\\abfnrtv\'"01234567xuU' else m[0], value)


def bracketed_paste(data):
    # Remove closing delimiters, including ones revealed by deleting a nested
    # delimiter. Other escapes are payload and must survive forced paste.
    clean = bytearray()
    for value in data:
        clean.append(value)
        if value == ord('~'):
            if clean.endswith(b'\x1b[201~'):
                del clean[-6:]
            elif clean.endswith(b'\x9b201~'):
                del clean[-5:]
    return b'\x1b[200~' + clean + b'\x1b[201~'


CONTROL_ENV = ('BATTY_CONTROL', 'BATTY_CONTROL_DIR', 'KITTY_LISTEN_ON', 'KILIX_RC_PASSWORD_FILE')


def launch(workspace, args, source=None):
    source = source or workspace.active(args.self or (args.type in ('background', 'overlay') and workspace.own is not None))
    data_source = source
    if args.source_window:
        data_source = next(iter(workspace.matching(args.source_window)), data_source)
    if args.os_window_title == 'current':
        if 'os_window_title' not in data_source:
            raise ValueError('This frontend cannot read the current OS window title')
        args.os_window_title = data_source['os_window_title']
    if args.title == 'current':
        args.title = data_source['title']
    if args.tab_title == 'current':
        active_in_tab = next((p for p in workspace.panes if p['tab'] == data_source['tab'] and p['tab_active']), data_source)
        args.tab_title = active_in_tab['page_title'] or active_in_tab['title']
    if args.match:
        matched = workspace.matching(args.match, True)
        if not matched:
            raise ValueError('No matching destination tab')
        source = next((p for p in matched if p['tab_active']), matched[0])
    if args.next_to:
        matched = workspace.matching(args.next_to)
        anchor = next(iter(matched), source)
        if args.type == 'tab' and not args.match:
            source = next((p for p in workspace.panes if p['window'] == anchor['window'] and p['active']), anchor)
        elif anchor['tab'] == source['tab']:
            source = anchor
        # Kitty ignores cross-tab next-to for window launches. --match selects
        # a destination tab explicitly; next-to only selects a pane within it.
    if args.cwd == 'current':
        workspace.load_process(data_source)
        foreground = data_source['_foreground']
        directory = (foreground[0]['cwd'] if foreground else '') or data_source['_process']['cwd']
    else:
        directory = args.cwd
    if not directory:
        raise ValueError('Cannot read source directory; supply --cwd DIRECTORY')
    directory = str(Path(directory).expanduser().resolve(strict=True))
    if not Path(directory).is_dir():
        raise ValueError('--cwd must name a directory')
    for value in (args.title, args.tab_title, args.os_window_title):
        if value is not None:
            title(value)
    for item in args.env:
        name, separator, value = item.partition('=')
        if not separator or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or '\0' in value:
            raise ValueError('--env requires NAME=VALUE with a valid variable name')
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if args.allow_remote_control and args.type not in ('overlay', 'background'):
        raise ValueError('--allow-remote-control requires an overlay or background launch')
    if args.type in ('background', 'overlay'):
        if args.keep_focus or args.location != 'default' or args.tab_title or args.os_window_title:
            raise ValueError('Placement and tab options require a window or tab launch')
        endpoint = source['_endpoint']
        if source['observe'] or source['exit_status'] is not None or source.get('disconnected'):
            raise ValueError('Launch requires a live controlling source pane')
        if args.type == 'background':
            if not command or args.hold or args.title:
                raise ValueError('Background launch requires a command and accepts no terminal options')
            workspace.load_process(data_source)
            env = data_source['_process']['env'].copy()
            if not env:
                raise ValueError('Cannot read source process environment')
            for key in CONTROL_ENV:
                env.pop(key, None)
            env['KITTY_WINDOW_ID'] = str(source['id'])
            if args.allow_remote_control:
                env.update(BATTY_CONTROL=endpoint, KITTY_LISTEN_ON='unix:' + endpoint)
            env.update(item.split('=', 1) for item in args.env)
            search = os.pathsep.join(os.path.join(directory, part) for part in os.get_exec_path(env))
            program = (os.path.join(directory, command[0]) if '/' in command[0]
                       else shutil.which(command[0], path=search))
            if not program:
                raise ValueError(f'Executable not found: {command[0]}')
            fields = [directory, program, *(f'{k}={v}' for k, v in env.items()), '', *command]
            request(endpoint, 'background', source['id'], b'\0'.join(map(os.fsencode, fields)) + b'\0')
            return
        if command[:3] == ['kilix', 'switch', '--scope'] and command[3:] in (['all'], ['page']):
            if not source['active']:
                request(endpoint, 'focus', source['id'])
            request(endpoint, 'pane-center', payload=b'\x01' if command[-1] == 'page' else b'')
            return
        if command == ['kitty', '+kitten', 'broadcast', '--match-tab', 'state:focused']:
            if not args.allow_remote_control:
                raise ValueError('Broadcast requires --allow-remote-control')
            command = [sys.executable, str(ROOT / 'tools/kitty_broadcast.py'), endpoint, str(source['tab'])]
        environment = list(args.env)
        if args.allow_remote_control:
            environment += ['BATTY_CONTROL=' + endpoint, 'KITTY_LISTEN_ON=unix:' + endpoint]
        argv = launch_command(directory, command, environment, hold=args.hold)
        if not args.allow_remote_control:
            argv = ['/usr/bin/env', *(item for key in CONTROL_ENV for item in ('-u', key)), *argv]
        payload = bytes([4]) + b'\0'.join(map(os.fsencode, [args.title or '', *argv])) + b'\0'
        pane = request(endpoint, 'launch', source['id'], payload)['id']
        return pane
    command = launch_command(directory, command, args.env, new_window=args.type == 'os-window', hold=args.hold)
    if args.type == 'os-window':
        return launch_os_window(workspace, args, command, directory)
    if args.type == 'tab' and args.location not in ('before', 'after', 'first', 'last', 'neighbor', 'default'):
        raise ValueError('Split locations require --type=window')
    direction = LOCATIONS[args.location]
    if args.location == 'split':
        direction = 1 if source['width'] >= source['height'] else 3
    name = 'kilix-auto-' + secrets.token_hex(12)
    placement = 0 if args.type != 'tab' else {'before': 1, 'after': 2, 'neighbor': 2,
                                            'first': 3, 'last': 4, 'default': 4}[args.location]
    if args.type == 'window' and source['layout'] != 'splits' and args.location in ('first', 'last'):
        placement = 5 if args.location == 'first' else 6
    payload = bytes((direction, 128, placement, args.keep_focus)) + name.encode() + b'\0'
    payload += (args.title or '').encode() + b'\0' + (args.tab_title or '').encode() + b'\0'
    payload += b'\0'.join(os.fsencode(x) for x in command) + b'\0'
    endpoint = source['_endpoint']
    pane = request(endpoint, 'session', source['id'], payload)['id']
    return pane


def font_default_path(workspace):
    root = Path(workspace.path).parent.parent if workspace.group else Path(workspace.path).parent
    private(root, True)
    return root / ('kitty-font-' + (workspace.group or Path(workspace.path).name) + '.json')


def read_font_default(workspace):
    path = font_default_path(workspace)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    with os.fdopen(fd) as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise ValueError('Unsafe Kitty font default file')
        data = json.loads(stream.read(4096))
    if set(data) != {'points', 'configured'} or any(type(v) not in (float, int) or not 0 < v <= 1000 for v in data.values()):
        raise ValueError('Invalid Kitty font default')
    return data


@contextmanager
def font_default_lock(workspace):
    path = font_default_path(workspace)
    fd = os.open(str(path) + '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise ValueError('Unsafe Kitty font lock')
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield path
    finally:
        os.close(fd)


def set_font(workspace, targets, operation, value, all_windows):
    points = float(value)
    if value and not points:
        raise ValueError("Font size is too small to represent")
    payload = struct.pack("<Bd", operation, points)
    def apply():
        for endpoint in dict.fromkeys(p['_endpoint'] for p in targets):
            request(endpoint, 'font-size', payload=payload)
    if not all_windows:
        apply()
        return
    with font_default_lock(workspace) as path:
        targets = Workspace(workspace.path).panes
        data = read_font_default(workspace)
        if data is None:
            appearance = request(workspace.path, 'checkpoint')['appearance']
            data = dict(points=appearance['configured_font_points'], configured=appearance['configured_font_points'])
        amount = float(value)
        old = data['points']
        points = (data['configured'] if not amount else amount if operation == 0 else
                  old + amount if operation == 1 else old - amount if operation == 2 else
                  old * amount if operation == 3 else old / amount)
        if not 0 < points <= 1000:
            raise ValueError('Global font default is out of range')
        apply()
        data['points'] = points
        fd, temporary = tempfile.mkstemp(prefix='.kitty-font-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def launch_os_window(workspace, args, command, directory):
    with font_default_lock(workspace):
        return _launch_os_window(workspace, args, command, directory)


def _launch_os_window(workspace, args, command, directory):
    argv = [str(ROOT / 'kilix')]
    if args.tab_title is not None:
        argv += ['--initial-title', args.tab_title]
    if args.os_window_title is not None or args.tab_title is not None:
        argv += ['--window-title', args.os_window_title if args.os_window_title is not None else args.tab_title]
    if args.title is not None:
        argv += ['--initial-pane-title', args.title]
    environment = os.environ.copy()
    default = read_font_default(workspace)
    if default is not None:
        environment['BATTY_FONT_POINTS'] = str(default['points'])
    environment['BATTY_KILIX_SKIP_INITIAL_RECOVERY'] = '1'
    environment.pop('BATTY_CONTROL', None)
    if workspace.group:
        environment['BATTY_COMPAT_GROUP'] = workspace.group
        environment['BATTY_CONTROL_DIR'] = str(Path(workspace.path).parent.parent)
    child = subprocess.Popen([*argv, '--', *command], cwd=directory, env=environment,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f'New frontend exited during startup (status {child.returncode})')
        try:
            endpoints = frontend_endpoints(environment.get('BATTY_CONTROL_DIR'))
        except FileNotFoundError:
            endpoints = []
        for _, endpoint, panes in endpoints:
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
                connection.settimeout(.3)
                try:
                    with socket_address(endpoint) as address:
                        connection.connect(address)
                    peer = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
                except OSError:
                    continue
            if peer == child.pid and panes:
                if args.keep_focus:
                    workspace.call('focus', workspace.active()['id'])
                return panes[0]['id']
        time.sleep(.05)
    child.terminate()
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=2)
    raise RuntimeError(f'New frontend {child.pid} did not register within ten seconds ({len(endpoints)} endpoints discovered)')


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('remote', choices=('@',))
    result.add_argument('--to', help='unix:/absolute/Batty/control.sock, or batty for caller discovery')
    result.add_argument('--password-file')
    result.add_argument('--password')
    result.add_argument('--use-password', choices=('never', 'always', 'if-available'))
    sub = result.add_subparsers(dest='action', required=True)
    names = ('ls', 'focus-window', 'focus-tab', 'close-window', 'close-tab', 'set-window-title',
             'set-tab-title', 'get-text', 'send-text', 'resize-window', 'resize-os-window',
             'goto-layout', 'action', 'set-font-size', 'load-config', 'get-pane-geometry')
    for name in names:
        p = sub.add_parser(name)
        p.add_argument('--match', '-m')
        p.add_argument('--self', action='store_true')
        if name in ('ls', 'send-text', 'close-window', 'close-tab', 'set-window-title', 'set-tab-title', 'set-font-size', 'resize-os-window'):
            p.add_argument('--all', action='store_true')
        if name in ('close-window', 'close-tab'):
            p.add_argument('--ignore-no-match', action='store_true')
        if name in ('set-window-title', 'set-tab-title'):
            p.add_argument('title', nargs='*')
        if name == 'ls':
            p.add_argument('--all-env-vars', action='store_true')
            p.add_argument('--match-tab', '-t')
        if name == 'get-text':
            p.add_argument('--extent', choices=('screen', 'all', 'selection', 'alternate', 'alternate_scrollback',
                                                  'first_cmd_output_on_screen', 'last_cmd_output',
                                                  'last_visited_cmd_output', 'last_non_empty_output'), default='screen')
            p.add_argument('--ansi', action='store_true')
            p.add_argument('--add-cursor', action='store_true')
        if name == 'send-text':
            p.add_argument('--match-tab', '-t')
            p.add_argument('--exclude-active', action='store_true')
            p.add_argument('--stdin', action='store_true')
            p.add_argument('--from-file')
            p.add_argument('--bracketed-paste', choices=('disable', 'auto', 'enable'), default='disable')
            p.add_argument('text', nargs='*')
        if name == 'resize-window':
            p.add_argument('--axis', '-a', choices=('horizontal', 'vertical', 'reset'), default='horizontal')
            p.add_argument('--increment', '-i', type=int, default=2)
        if name == 'resize-os-window':
            p.add_argument('--action', dest='window_action', choices=OS_WINDOW_ACTIONS, default='resize')
            p.add_argument('--incremental', action='store_true')
            p.add_argument('--width', type=int, default=0)
            p.add_argument('--height', type=int, default=0)
            p.add_argument('--unit', choices=('cells', 'pixels'), default='cells')
        if name == 'goto-layout':
            p.add_argument('layout', choices=LAYOUTS)
        if name == 'action':
            p.add_argument('operation')
            p.add_argument('operation_args', nargs='*')
        if name == 'set-font-size':
            p.add_argument('size')
    for name in ('launch', 'new-window'):
        p = sub.add_parser(name)
        p.add_argument('--type', choices=('window', 'tab', 'os-window', 'overlay', 'background'), default='window')
        p.add_argument('--location', choices=tuple(LOCATIONS), default='default')
        p.add_argument('--next-to')
        p.add_argument('--source-window')
        p.add_argument('--os-window-title')
        p.add_argument('--match', '-m')
        p.add_argument('--self', action='store_true')
        p.add_argument('--cwd', default='current')
        p.add_argument('--title', '--window-title')
        p.add_argument('--tab-title')
        p.add_argument('--allow-remote-control', action='store_true')
        p.add_argument('--keep-focus', action='store_true')
        p.add_argument('--hold', action='store_true')
        p.add_argument('--env', action='append', default=[])
        # Preserve the earlier adapter's explicit Batty launch interface.
        p.add_argument('--socket')
        p.add_argument('--target')
        p.add_argument('--pane-title')
        p.add_argument('command', nargs=argparse.REMAINDER)
    return result


def main(arguments=None):
    args = parser().parse_args(arguments)
    endpoint = args.to
    if not endpoint and not (os.environ.get('BATTY_CONTROL') or os.environ.get('BATTY_CONTROL_DIR')):
        endpoint = os.environ.get('KITTY_LISTEN_ON')
    if endpoint == 'batty':
        endpoint = None
    if endpoint and endpoint.startswith('unix:'):
        endpoint = endpoint[5:]
    if endpoint and not endpoint.startswith('/'):
        raise ValueError('--to requires a local absolute Batty endpoint')
    if args.action in ('launch', 'new-window') and (args.socket or args.target or args.pane_title is not None):
        if args.hold or args.next_to or args.match or args.source_window or args.os_window_title or args.location not in ('after', 'default'):
            raise ValueError('Use Kitty launch options together, or Batty --socket/--target/--pane-title options')
        argv = [str(ROOT / 'kilix'), 'launch', '--type', args.type, '--cwd', args.cwd]
        for option, value in (('--socket', args.socket or endpoint), ('--target', args.target),
                              ('--pane-title', args.pane_title if args.pane_title is not None else args.title),
                              ('--tab-title', args.tab_title)):
            if value is not None:
                argv += [option, value]
        for value in args.env:
            argv += ['--env', value]
        if args.allow_remote_control:
            argv.append('--allow-remote-control')
        if args.self:
            argv.append('--self')
        if args.keep_focus:
            argv.append('--keep-focus')
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        os.execv(argv[0], [*argv, '--', *command])
    path, action = resolve_endpoint(endpoint), args.action
    if action == 'get-pane-geometry' and args.match and re.fullmatch(r'id:[1-9][0-9]*', args.match):
        # The SDK polls a known pane on its resolved frontend. Avoid a process
        # inventory on this path. A different grouped window may own the ID.
        try:
            geometry = request(path, 'geometry', int(args.match[3:]))
        except RuntimeError as error:
            if str(error) != 'Pane does not exist' or not compat_group(path):
                raise
        else:
            print(json.dumps(geometry))
            return
    workspace = Workspace(path)
    if action in ('launch', 'new-window'):
        result = launch(workspace, args)
        if result is not None:
            print(result)
        return
    if action == 'ls':
        panes = ([workspace.active(True)] if args.self else
                 workspace.targets(args) if args.match or args.match_tab else workspace.panes)
        listing = workspace.listing(panes)
        if not args.all_env_vars:
            envs = [p['env'] for window in listing for tab in window['tabs'] for p in tab['windows']]
            common = set.intersection(*(set(env.items()) for env in envs)) if len(envs) > 1 else set()
            for env in envs:
                for key, _ in common:
                    env.pop(key, None)
        print(json.dumps(listing, ensure_ascii=True))
        return
    if action == 'load-config':
        ticket = request(path, 'reload-settings')['ticket']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = request(path, 'reload-status', ticket)
            if state['done']:
                if state['status']:
                    raise RuntimeError(f'Settings reload failed (status {state["status"]})')
                return
            time.sleep(.03)
        raise RuntimeError('Settings reload timed out')
    # The Kilix CLI expresses adjacent-page navigation through the pane SDK's
    # tab:left/tab:right targets. Resolve those within the focused OS window.
    if action == 'focus-tab' and args.match in ('id:left', 'id:right'):
        active = workspace.active()
        tabs = sorted({p['tab']: p['page_index'] for p in workspace.panes
                       if p['window'] == active['window']}.items(), key=lambda item: item[1])
        ids = [identity for identity, _ in tabs]
        offset = -1 if args.match == 'id:left' else 1
        args.match = f'id:{ids[(ids.index(active["tab"]) + offset) % len(ids)]}'
    targets = workspace.targets(args, action.endswith('-tab') or action in ('set-tab-title', 'goto-layout'))
    if action == 'get-pane-geometry':
        if len(targets) != 1:
            raise ValueError('Select exactly one live pane')
        print(json.dumps(workspace.call('geometry', targets[0]['id'])))
        return
    if action == 'get-text':
        flags = {'all': 0, 'selection': 1, 'screen': 2, 'alternate': 34, 'alternate_scrollback': 32,
                 'last_cmd_output': 64, 'first_cmd_output_on_screen': 65,
                 'last_visited_cmd_output': 66, 'last_non_empty_output': 67}[args.extent] | (4 if args.ansi else 0) | (8 if args.add_cursor else 0)
        sys.stdout.write(workspace.call('dump', targets[0]['id'], bytes([flags | 16])))
        return
    if action == 'send-text':
        data = sys.stdin.buffer.read(LIMIT) if args.stdin else b''
        if args.from_file:
            with open(args.from_file, 'rb') as stream:
                data += stream.read(LIMIT)
        data += decode_text(' '.join(args.text)).encode()
        if len(data) > LIMIT - 16:
            raise ValueError('Input exceeds the atomic control packet limit')
        if args.bracketed_paste == 'enable':
            data = bracketed_paste(data)
        if len(data) > LIMIT - 16:
            raise ValueError('Input exceeds the atomic control packet limit')
        for pane in targets:
            workspace.call('paste' if args.bracketed_paste == 'auto' else 'send', pane['id'], data)
        return
    if action == 'set-font-size':
        raw = args.size
        operation = '+-*/'.find(raw[:1]) + 1 if raw[:1] in ('+', '-', '*', '/') else 0
        try:
            value = Decimal(raw[1:] if operation else raw)
        except InvalidOperation:
            raise ValueError('Font size must be a finite number of points') from None
        if not value.is_finite() or not 0 <= value <= 1000:
            raise ValueError('Font size must be 0–1000 points inclusive')
        if not value:
            operation = 0  # Kitty treats a zero amount as reset for every operator.
        set_font(workspace, targets, operation, value, args.all)
        return
    if action == 'resize-os-window':
        operation = OS_WINDOW_ACTIONS.index(args.window_action)
        requests = {}
        for pane in targets:
            endpoint = pane['_endpoint']
            if endpoint in requests:
                continue
            width, height = args.width, args.height
            if args.window_action == 'resize':
                if args.unit == 'cells':
                    width *= pane['cell_width']
                    height *= pane['cell_height']
                if args.incremental:
                    width += pane['os_window_width']
                    height += pane['os_window_height']
                else:
                    width = width or pane['os_window_width']
                    height = height or pane['os_window_height']
                if not (1 <= width <= 16384 and 1 <= height <= 16384):
                    raise ValueError('Window dimensions are out of range')
            else:
                width = height = 0
            requests[endpoint] = struct.pack('<BII', operation, width, height)
        for endpoint, payload in requests.items():
            request(endpoint, 'os-window', payload=payload)
        return
    if action in ('close-window', 'close-tab'):
        targets = sorted(targets, key=lambda p: not p.get('overlay_parent'))
    seen = set()
    for pane in targets:
        identity = pane['id']
        if action in ('set-tab-title', 'goto-layout', 'focus-tab'):
            if pane['tab'] in seen:
                continue
            seen.add(pane['tab'])
            pane = next((p for p in targets if p['tab'] == pane['tab'] and p['tab_active']), pane)
            identity = pane['id']
        if action in ('focus-window', 'focus-tab'):
            workspace.call('focus', identity)
            break
        elif action in ('close-window', 'close-tab'):
            workspace.call('close', identity)
        elif action in ('set-window-title', 'set-tab-title'):
            workspace.call('pane-rename' if action == 'set-window-title' else 'rename', identity, title(' '.join(args.title)).encode())
        elif action == 'goto-layout':
            workspace.call('layout', identity, bytes([LAYOUTS.index(args.layout)]))
        elif action == 'resize-window':
            if args.axis == 'reset':
                workspace.call('reset-sizes', identity)
            else:
                if not -1000 <= args.increment <= 1000:
                    raise ValueError('Resize increment must be between -1000 and 1000 cells')
                workspace.call('resize-cells', identity, struct.pack('<Bi', args.axis == 'horizontal', args.increment))
            break  # Kitty resizes only the first matching pane.
        elif action == 'action':
            if args.operation == 'scroll_to_prompt':
                if args.operation_args not in (['-1'], ['1']):
                    raise ValueError('scroll_to_prompt requires -1 or 1')
                workspace.call('scroll-prompt', identity, b'\xff' if args.operation_args == ['-1'] else b'\1')
            elif args.operation in ('move_tab_forward', 'move_tab_backward'):
                workspace.call('move-tab', identity, b'\1' if args.operation.endswith('forward') else b'\xff')
            elif args.operation == 'toggle_fullscreen':
                request(pane['_endpoint'], 'os-window', payload=struct.pack('<BII', 0, 0, 0))
            elif args.operation == 'next_layout':
                workspace.call('layout', identity, b'\xff')
            elif args.operation == 'reset_window_sizes':
                workspace.call('reset-sizes', identity)
            else:
                raise ValueError(f'Unsupported workspace action: {args.operation}')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, RuntimeError, re.error, subprocess.SubprocessError) as error:
        print(f'batty-kitten: {error}', file=sys.stderr)
        sys.exit(1)
