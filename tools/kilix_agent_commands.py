#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Public agent commands over the shared native Batty host backend."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
PROVIDER = ROOT / 'third_party/kilix-commands'
sys.path[:0] = [str(PROVIDER / 'config'), str(ROOT / 'third_party/kilix-desktop/src/config')]
import agent_control as control
import agent_actions as actions

SCHEMA = 'batty.actions/v1'
SOCKET = None


def host():
    from kilix_agent_host import Client
    return Client


def identity(value):
    actions.fields(value, ('pane_id', 'identity'), label='native identity')
    native = value['identity']
    if (type(value['pane_id']) is not int or value['pane_id'] <= 0 or not isinstance(native, dict)
            or native.get('schema') != 'batty.pane-identity/v1'
            or native.get('pane_id') != value['pane_id']):
        raise control.ControlError('identity must be the complete native identity from agent-control context/list')


def agent_argv(params, deadline):
    from agent_programs import resolve_agent_command
    name = params['agent']
    executable = resolve_agent_command(control.PROGRAMS.get(name, name))
    if not executable:
        raise control.ControlError(f'{name} is not installed; install it explicitly')
    options = dict(prompt=None, resume=None, model=None, reasoning_effort=None,
                   coding_yolo=False, trust_folder=False, agent_arg=[])
    options.update(params)
    return control.agent_argv(SimpleNamespace(**options), executable,
                              Path(params['cwd']), deadline=deadline)


def translate(native, requested=None):
    facts = native.get('facts', {})
    creation = native['operation'] in ('pane.open', 'agent.launch')
    status = ('planned' if native['state'] == 'validated' else
              'created' if creation and native['state'] == 'accepted' and facts.get('created_pane_id') else native['state'])
    return dict(schema=SCHEMA, operation_id=native['operation_id'], operation=native['operation'],
                status=status, pane_created_verified=bool(facts.get('created_pane_id')),
                pane_id=facts.get('created_pane_id'), delivery_verified=False,
                completion_verified=False, native_receipt=native,
                requested=requested)


def dispatch(request, client=None):
    request = actions.validate(request)
    params = request['params']
    if request['operation'] == 'agent.deliver' and (
            params.get('envelope') or 'finish_staged_message_id' in params
            or 'previous_completed_suggestion_id' in params):
        raise control.ControlError('this delivery requires upstream composer and receipt verification')
    selected = client or host()(socket=SOCKET, caller_pane=request['source']['pane_id'],
                                timeout=request['timeout'])
    if request['operation'] == 'operation.status':
        saved = selected.status(request['operation_id'])
        if saved.get('caller') != request['source']['identity']:
            raise control.ControlError('operation belongs to another caller identity')
        return translate(saved)
    body = dict(target=request['target']['pane_id'], expect=request['target']['identity'],
                expect_caller=request['source']['identity'])
    operation = request['operation']
    if operation in ('pane.open', 'agent.launch'):
        if params.get('bias', 50) != 50:
            raise control.ControlError('native guarded launch currently requires equal split bias')
        body.update(argv=params['argv'] if operation == 'pane.open' else agent_argv(params, time.monotonic()+request['timeout']),
                    cwd=params['cwd'], title=params['title'],
                    type='tab' if params['placement'] == 'new-tab' else 'pane',
                    direction=params.get('direction', 'right'))
    elif operation == 'agent.deliver':
        body.update(text=params['text'], submit=True,
                    submit_key='Tab' if params.get('mode') == 'defer' else 'Enter')
    native = selected.execute(operation, body, request['operation_id'],
                              dry_run=request['dry_run'], timeout=request['timeout'])
    return translate(native, params if operation == 'agent.launch' else None)


def capabilities():
    value = actions.capabilities()
    value.update(schema=SCHEMA, identity_schema='batty.pane-identity/v1',
                 receipt_schema='batty.agent-operation/v1', delivery_agents=[],
                 delivery_semantics='host input acceptance only; use Ralph for native application delivery')
    value['request']['identity'] = {'required': ['pane_id', 'identity']}
    value['operations']['pane.open']['split_bias'] = [50]
    value['operations']['agent.launch']['split_bias'] = [50]
    value['operations']['agent.deliver']['optional'] = ['mode']
    value['operations']['agent.deliver']['modes'] = ['steer', 'defer']
    return value


def install_workflow_adapter():
    actions.SCHEMA = SCHEMA
    actions.identity = identity
    actions.dispatch = dispatch
    import agent_context

    def collect(*, caller_pane=None, target=None, expected=None, **unused):
        value = host()(socket=SOCKET, caller_pane=caller_pane).context(target)
        native = value['caller']
        value['caller'] = (dict(status='observed', pane_id=native['pane_id'], identity=native)
                           if native else {'status': 'unavailable'})
        return value

    agent_context.collect = collect


def action_cli(argv):
    global SOCKET
    parser = argparse.ArgumentParser(prog='kilix action', description=__doc__)
    parser.add_argument('--socket', help='explicit absolute Batty frontend socket for external controllers')
    parser.add_argument('--request-json', choices=('-',))
    parser.add_argument('command', nargs='?', choices=('capabilities',))
    args = parser.parse_args(argv)
    SOCKET = args.socket or SOCKET
    if args.command == 'capabilities' and not args.request_json:
        print(json.dumps(capabilities()))
        return 0
    if args.command or not args.request_json:
        parser.error('use capabilities or --request-json -')
    raw = sys.stdin.buffer.read(actions.MAX_REQUEST+1)
    if len(raw) > actions.MAX_REQUEST or not raw.strip():
        parser.error('supply one JSON request of at most 16 KiB')
    try:
        result = dispatch(json.loads(raw, object_pairs_hook=actions.unique_object))
    except (OSError, RuntimeError, ValueError) as error:
        result = dict(schema=SCHEMA, status='error', error=str(error)[:240],
                      delivery_verified=False, completion_verified=False)
    print(json.dumps(result))
    return 0 if result['status'] in ('planned', 'created', 'accepted') else 1


def parse_identity(value):
    result = json.loads(value, object_pairs_hook=actions.unique_object)
    if not isinstance(result, dict) or result.get('schema') != 'batty.pane-identity/v1':
        raise ValueError('--expect-identity requires the whole identity JSON from context/list')
    return result


def control_cli(argv):
    parser = control.parser()
    parser.prog = 'kilix agent-control'
    parser.add_argument('--socket', help='explicit absolute frontend socket; external callers also require --caller-pane')
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    for name, child in sub.choices.items():
        for option in child._actions:
            if option.dest == 'expect_broker':
                child._option_string_actions.pop('--expect-broker')
                option.option_strings = ['--expect-identity']
                option.dest = 'expect_identity'
                option.type = parse_identity
                option.help = 'complete Batty native identity JSON from context/list'
                child._option_string_actions['--expect-identity'] = option
        if name in ('send', 'key', 'new-tab', 'split'):
            child.add_argument('--operation-id', default=None)
    args = parser.parse_args(argv)
    if getattr(args, 'grid', None):
        parser.error('Batty session grids require a guarded grid-placement backend')
    client = host()(socket=args.socket or SOCKET, caller_pane=args.caller_pane)
    if args.action == 'list':
        result = dict(schema='batty.agent-control/v1', panes=client.snapshot(), caller_pane=client.caller)
    elif args.action == 'context':
        result = client.context(args.target)
        if args.expect_identity is not None and result['target'] != args.expect_identity:
            raise ValueError('stale target identity')
    elif args.action == 'deliver':
        from kilix_agent_delivery import deliver
        result = deliver(client, args)
        print(json.dumps(result))
        return 0 if result['delivery_verified'] else 1
    elif args.action == 'dump':
        if not 1 <= args.lines <= 500:
            raise ValueError('--lines must be between 1 and 500')
        captured = client.capture(args.pane)
        print('\n'.join(captured['text'].splitlines()[-args.lines:]))
        return 0
    else:
        current = client.context(args.pane)
        body = dict(target=args.pane, expect=args.expect_identity, expect_caller=current['caller'])
        if args.action in ('new-tab', 'split'):
            params = vars(args) | {'placement': args.action}
            if getattr(args, 'bias', 50) != 50:
                raise ValueError('native guarded launch currently requires equal split bias')
            body.update(argv=agent_argv(params, time.monotonic()+15), cwd=args.cwd, title=args.title,
                        type='tab' if args.action == 'new-tab' else 'pane',
                        direction=getattr(args, 'direction', 'right'))
            # Validate native ownership, argv and cwd before changing client trust.
            trusted = None
            if args.trust_folder and not args.dry_run:
                client.execute('agent.launch', body, args.operation_id, dry_run=True)
                from agent_trust import trust
                trusted = trust(args.agent, str(Path(args.cwd).expanduser()))
            result = client.execute('agent.launch', body, args.operation_id, dry_run=args.dry_run)
            if trusted is not None:
                result = dict(result, folder_trust=trusted)
        elif args.action == 'key':
            keys = {'enter': 'Enter', 'escape': 'Escape', 'tab': 'Tab', 'ctrl-c': 'Ctrl+C',
                    'up': 'Up', 'down': 'Down', 'left': 'Left', 'right': 'Right'}
            if args.key not in keys:
                raise ValueError('this key is not supported by the guarded host API')
            body['key'] = keys[args.key]
            result = client.execute('agent.key', body, args.operation_id)
        else:
            if args.file:
                fd = os.open(args.file, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                with os.fdopen(fd, 'rb') as source:
                    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                        raise ValueError('input file must be regular')
                    value = source.read(1025).decode('utf-8')
            else:
                value = args.text
            value = control.plain_text(value, 'input')
            if args.action == 'send' and value.lstrip().startswith(('/', '!', '#')) and not args.allow_command:
                raise ValueError('client commands require --allow-command')
            body.update(text=value, submit=args.submit)
            result = client.execute('agent.deliver', body, args.operation_id)
    print(json.dumps(result))
    return 0 if result.get('state', 'accepted') in ('accepted', 'validated') else 1


def main(argv=None):
    global SOCKET
    args = list(sys.argv[1:] if argv is None else argv)
    command = args.pop(0)
    if command == 'session':
        from kilix_session_commands import main as session_main
        return session_main(args)
    if command == 'skills':
        import agent_skills
        agent_skills.STORE = '.batty-skill-bundles'
        return agent_skills.main(args)
    SOCKET = None
    if args and (args[0] == '--socket' or args[0].startswith('--socket=')):
        option = args.pop(0)
        SOCKET = option.partition('=')[2] if '=' in option else (args.pop(0) if args else '')
        if not SOCKET or not Path(SOCKET).is_absolute():
            raise ValueError('--socket requires an absolute path')
    install_workflow_adapter()
    if command == 'action':
        return action_cli(args)
    if command == 'agent-control':
        return control_cli(args)
    # The legacy workflow pin encodes two operator-selected profile fields
    # as client argv. Enable only these exact values on the workflow route.
    control.AGENT_ARG_PATTERNS = control.AGENT_ARG_PATTERNS | {
        'codex': (re.compile(r'--config=service_tier="(?:default|priority)"'),),
        'claude': (re.compile(r'--effort=(?:low|medium|high|xhigh|max)'),),
    }
    import agent_workflows
    if '--registry' not in args and not any(a.startswith('--registry=') for a in args):
        config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')
        args[:0] = ['--registry', str(config/'batty/agent-workflows.json')]
    return agent_workflows.main(args)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, control.ControlError) as error:
        print(f'kilix agent: {error}', file=sys.stderr)
        raise SystemExit(1)
