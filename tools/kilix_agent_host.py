#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Native Batty agent identities and durable, at-most-once host submission receipts.

An accepted receipt proves host queue acceptance, never agent acknowledgment.
An uncertain receipt is deliberately not replayed: the host may have acted.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import struct
import time

from control import DIRECTIONS, LIMIT, OPERATIONS, Rejected, events, request
from control_paths import ancestors, private, resolve_endpoint
from local_process import pane_process, process_owner
from kilix_remote import managed_shell


class HostError(ValueError):
    pass


KEYS = {'Enter': b'\r', 'Escape': b'\x1b', 'Tab': b'\t', 'Backspace': b'\x7f',
        'Ctrl+C': b'\x03', 'Ctrl+D': b'\x04', 'Up': b'\x1b[A',
        'Down': b'\x1b[B', 'Right': b'\x1b[C', 'Left': b'\x1b[D'}
OPS = ('pane.open', 'agent.launch', 'agent.deliver', 'agent.key', 'operation.status')
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,95}')


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':')).encode()


def _directory():
    base = Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')
    path = base / 'batty/agent-operations'
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(path, True)
    return path


def _open(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        os.close(fd)
        raise HostError('Unsafe operation record')
    return fd


def _save(path, value):
    temporary = path.with_name('.'+secrets.token_hex(16))
    try:
        fd = _open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(_json(value)); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def _load(path):
    try: fd = _open(path, os.O_RDONLY)
    except FileNotFoundError: return None
    with os.fdopen(fd, 'rb') as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise HostError('Operation record exceeds limit')
    value = json.loads(data)
    if not isinstance(value, dict) or value.get('schema') != 'batty.agent-operation/v1':
        raise HostError('Invalid operation record')
    return value


def _operation_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise HostError('operation_id must be 1-96 safe ASCII characters')
    return value


class Client:
    def __init__(self, socket=None, caller_pane=None, timeout=15):
        self.explicit_socket = socket
        self.caller_pane = caller_pane
        self.path = None
        self.caller = None
        self.timeout = timeout
        self.deadline = None

    def _remaining(self):
        value = self.timeout if self.deadline is None else self.deadline-time.monotonic()
        if value <= 0: raise TimeoutError("Operation deadline exceeded")
        return value

    def _snapshot(self):
        self.path = resolve_endpoint(self.explicit_socket)
        private(Path(self.path).parent, True); private(Path(self.path), False)
        self.capabilities = request(self.path, 'ping', timeout=self._remaining())
        state = events(self.path, timeout=self._remaining())
        epoch = state['epoch']
        panes = state['panes']
        lineage = set(ancestors())
        actual = [p for p in panes if p['pid'] in lineage and pane_process(p, self.path) is not None]
        # A child must not impersonate another pane by supplying --caller.
        if actual:
            controls = [p for p in actual if not p['observe']]
            chosen = controls if controls else actual
            if len(chosen) != 1:
                raise HostError('Caller identity is ambiguous')
            caller = chosen[0]
            if self.caller_pane is not None and self.caller_pane != caller['id']:
                raise HostError('Explicit caller does not match the actual tool runner')
            self.basis = 'process_ancestry'
        else:
            if self.explicit_socket is None or self.caller_pane is None:
                raise HostError('External controllers require explicit socket and caller_pane')
            matches = [p for p in panes if p['id'] == self.caller_pane]
            if len(matches) != 1:
                raise HostError('Caller pane is absent')
            caller = matches[0]
            self.basis = 'explicit_local_controller'
        result = []
        for p in panes:
            verified = pane_process(p, self.path)
            identity = None
            if verified is not None:
                identity = dict(schema='batty.pane-identity/v1', frontend_epoch=epoch,
                                pane_id=p['id'], session_epoch=p['session_epoch'],
                                session=p['session'], session_dir=p['session_dir'],
                                pid=p['pid'], process_start=verified[2],
                                owner_pid=process_owner(p | {'_endpoint': self.path}))
            result.append(p | {'identity': identity})
        self.caller = caller['id']
        self.origin = next(p for p in result if p['id'] == self.caller)
        self.epoch = epoch
        return result

    def snapshot(self):
        return self._snapshot()

    def context(self, target=None):
        panes = self._snapshot()
        selected = self._select(panes, target) if target is not None else None
        return dict(schema='batty.agent-context/v1', read_only=True,
                    identity_basis=self.basis, caller=self.origin['identity'],
                    caller_observe=self.origin['observe'],
                    target=selected['identity'] if selected else None,
                    backend={'name': 'batty',
                             'operations': list(OPS) if 'guarded' in self.capabilities['operations'] else ['operation.status'],
                             'mutable': bool('guarded' in self.capabilities['operations'] and not self.origin['observe'] and self.origin['identity']),
                             'receipt_schema': 'batty.agent-operation/v1'},
                    rules=['Reacquire identities after frontend reattachment.',
                           'Host acceptance is not agent acknowledgment or completion.'])

    @staticmethod
    def _select(panes, target):
        if type(target) is not int or target <= 0:
            raise HostError('target must be a positive native pane ID')
        matches = [p for p in panes if p['id'] == target]
        if len(matches) != 1:
            raise HostError('Target pane is absent or ambiguous')
        return matches[0]

    @staticmethod
    def _live(pane, mutable=True):
        if pane['identity'] is None or pane['disconnected'] or pane['exit_status'] is not None:
            raise HostError('Pane has no verified live local identity')
        if mutable and pane['observe']:
            raise HostError('Observer pane cannot authorize mutations or receive input')

    def _guard(self, operation, target, payload, *, raw=False):
        self._live(self.origin, operation != 'dump')
        if target is not None:
            self._live(target, operation != 'dump')
        guard = struct.pack('<BQQQQ', OPERATIONS[operation], int(self.epoch, 16),
                            self.caller, int(self.origin['session_epoch'], 16),
                            int(target['session_epoch'], 16) if target else 0)
        return request(self.path, 'guarded', target['id'] if target else 0,
                       guard+payload, raw=raw, timeout=self._remaining())

    def capture(self, target, expect=None, extent='screen'):
        panes = self._snapshot(); pane = self._select(panes, target)
        if expect is not None and pane['identity'] != expect:
            raise HostError('Stale target identity')
        if extent not in ('screen', 'all'):
            raise HostError('capture extent must be screen or all')
        text = self._guard('dump', pane, b'\2' if extent == 'screen' else b'', raw=True)
        return dict(schema='batty.agent-capture/v1', identity=pane['identity'], text=text)

    def status(self, operation_id):
        value = _load(_directory() / (_operation_id(operation_id)+'.json'))
        if value is None:
            raise HostError('Unknown operation_id')
        return value

    def execute(self, operation, body, operation_id=None, *, dry_run=False, timeout=None):
        if operation == 'operation.status':
            return self.status(body['operation_id'])
        if operation not in OPS or not isinstance(body, dict):
            raise HostError('Unsupported operation or request body')
        duration = self.timeout if timeout is None else timeout
        if type(duration) not in (int, float) or not 1 <= duration <= 60:
            raise HostError('timeout must be 1-60 seconds')
        if type(dry_run) is not bool: raise HostError('dry_run must be boolean')
        self.deadline = time.monotonic()+duration
        operation_id = _operation_id(operation_id or secrets.token_hex(16))
        fingerprint = hashlib.sha256(_json({'operation': operation, 'body': body})).hexdigest()
        directory = _directory() if not dry_run else None
        path = directory/(operation_id+'.json') if directory else None
        lock = _open(directory/(operation_id+'.lock'), os.O_RDWR | os.O_CREAT) if directory else -1
        try:
            if lock >= 0:
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); break
                    except BlockingIOError:
                        self._remaining(); time.sleep(.01)
            previous = _load(path) if path else None
            if previous is not None:
                if previous['request_sha256'] != fingerprint:
                    raise HostError('operation_id already belongs to a different request')
                return previous
            panes = self._snapshot(); self._live(self.origin)
            if 'guarded' not in self.capabilities['operations']:
                raise HostError('Endpoint does not support guarded mutations')
            if 'expect_caller' in body and body['expect_caller'] != self.origin['identity']:
                raise HostError('Stale caller identity')
            pane = self._select(panes, body.get('target', self.caller)); self._live(pane)
            if operation in ('agent.deliver', 'agent.key') and pane['id'] == self.caller:
                raise HostError('Refusing input into the controlling pane')
            if operation in ('agent.deliver', 'agent.key') and body.get('expect') != pane['identity']:
                raise HostError('A current expect identity is required for input')
            if 'expect' in body and body['expect'] != pane['identity']:
                raise HostError('Stale target identity')
            allowed = {'target', 'expect', 'expect_caller'}
            if operation in ('pane.open', 'agent.launch'):
                allowed |= {'argv', 'cwd', 'title', 'direction', 'type'}
                argv = body.get('argv')
                if not isinstance(argv, list) or not argv or not argv[0] or any(not isinstance(v, str) or '\0' in v for v in argv):
                    raise HostError('argv must contain NUL-free strings with a nonempty executable')
                if body.get('type', 'pane') not in ('pane', 'tab'):
                    raise HostError('type must be pane or tab')
                direction = body.get('direction', 'right')
                if direction not in DIRECTIONS:
                    raise HostError('Invalid split direction')
                cwd = str(Path(body.get('cwd', os.getcwd())).resolve(strict=True))
                if not Path(cwd).is_dir(): raise HostError('cwd must be a directory')
                title = body.get('title')
                if title is not None and (not isinstance(title, str) or len(title.encode()) > 255 or any(ord(c)<32 or 127<=ord(c)<=159 for c in title)):
                    raise HostError('title must be printable UTF-8, at most 255 bytes')
                argv = [managed_shell(), '--noprofile', '--norc', '-c',
                        'cd -- "$1" || exit; shift; exec -- "$@"', 'batty-agent-launch', cwd, *argv]
                if len(argv)>128: raise HostError('Too many launch arguments')
                name = 'kilix-auto-'+secrets.token_hex(12)
                payload = bytes((DIRECTIONS.index(direction), 0))+name.encode()+b'\0'+b'\0'.join(os.fsencode(v) for v in argv)+b'\0'
                native = 'session'; target = pane if body.get('type', 'pane') == 'pane' else None
            elif operation == 'agent.deliver':
                allowed |= {'text', 'submit', 'submit_key'}
                text = body.get('text'); submit = body.get('submit', False)
                if not isinstance(text, str) or '\0' in text or type(submit) is not bool:
                    raise HostError('Delivery requires NUL-free text and boolean submit')
                submit_key = body.get('submit_key', 'Enter')
                if submit_key not in ('Enter', 'Tab'): raise HostError('submit_key must be Enter or Tab')
                if 'submit_key' in body and not submit: raise HostError('submit_key requires submit=true')
                payload = text.encode(); native = 'paste'; target = pane
            else:
                allowed |= {'key'}
                if body.get('key') not in KEYS: raise HostError('Unsupported key')
                payload = KEYS[body['key']]; native = 'send'; target = pane
            if set(body)-allowed: raise HostError('Unknown request fields: '+', '.join(sorted(set(body)-allowed)))
            if len(payload)+49>LIMIT: raise HostError('Request exceeds control limit')
            if dry_run:
                return dict(schema='batty.agent-operation/v1', operation_id=operation_id,
                            operation=operation, state='validated', dry_run=True,
                            caller=self.origin['identity'], target=pane['identity'],
                            facts={'host_accepted': False, 'agent_acknowledged': False, 'agent_completed': False})
            receipt = dict(schema='batty.agent-operation/v1', operation_id=operation_id,
                           operation=operation, request_sha256=fingerprint, state='uncertain',
                           caller=self.origin['identity'], target=pane['identity'],
                           facts={'host_accepted': None, 'agent_acknowledged': False,
                                  'agent_completed': False}, created_at=time.time())
            # Crash after this write is uncertain, even if no bytes were sent.
            _save(path, receipt)
            try:
                result = self._guard(native, target, payload)
                receipt['facts']['host_accepted'] = True
                if operation in ('pane.open', 'agent.launch'):
                    receipt['facts']['created_pane_id'] = result['id']
                    receipt['facts']['ready'] = False
                    # A fast-exiting command can disappear before identity acquisition.
                    created = self._select(self._snapshot(), result['id'])
                    receipt['target'] = created['identity']
                    if title is not None:
                        self._guard('rename' if body.get('type') == 'tab' else 'pane-rename', created, title.encode())
                        receipt['facts']['title_applied'] = True
                elif operation == 'agent.deliver':
                    receipt['facts']['text_accepted'] = True
                    receipt['facts']['submit_accepted'] = False
                    if submit:
                        self._guard('send', target, KEYS[submit_key])
                        receipt['facts']['submit_key'] = submit_key
                        receipt['facts']['submit_accepted'] = True
                receipt['state'] = 'accepted'
            except Rejected as error:
                # A remote-owner failure may follow an accepted enqueue/send.
                # Only dispatch preconditions prove that nothing was submitted.
                precondition = str(error) in {
                    'Malformed control request', 'Unknown operation', 'Endpoint is read-only',
                    'Caller outside endpoint scope', 'Operation outside pane scope',
                    'Pane outside endpoint scope', 'Pane does not exist',
                    'Stale frontend identity', 'Stale or non-controlling caller identity',
                    'Stale or non-controlling target identity', 'Observer pane cannot receive input'}
                if precondition and receipt['facts']['host_accepted'] is not True:
                    receipt['state'] = 'rejected'
                    receipt['facts']['host_accepted'] = False
                receipt['error'] = str(error)
            except (OSError, RuntimeError, ValueError, KeyError) as error:
                receipt['error'] = type(error).__name__+': '+str(error)
            _save(path, receipt)
            return receipt
        finally:
            if lock >= 0: os.close(lock)
            self.deadline = None
