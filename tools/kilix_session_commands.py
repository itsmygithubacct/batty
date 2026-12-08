#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Bind the pinned session lifecycle to Batty's private roots and guarded tabs."""
import os
from pathlib import Path

from kilix_model_commands import environment, ROOT


def main(args):
    storage = environment()
    os.environ['KILIX_AGENT_RUNS_HOME'] = str(storage / 'agent-runs')
    from kilix_session import cli, manager, panes
    import session_grid
    from kilix_agent_host import Client

    original_plan = manager._plan

    def plan(spec, root):
        spec, record = original_plan(spec, root)
        if spec.placement == 'grid':
            raise cli.SessionError('Batty session grids require a guarded grid-placement backend')
        record['worker_argv'] = [str(ROOT / 'kilix'), 'session', '--root',
                                 str(Path(record['run_dir']).parent), '_worker', record['run_id']]
        return spec, record

    def submit(files, spec, record, *, client=None):
        client = client or Client(caller_pane=spec.source_pane)
        caller = client.context()['caller']
        if not caller or spec.expect_broker:
            raise cli.SessionError('session launch requires a verified native Batty caller')
        body = dict(target=caller['pane_id'], expect=caller, expect_caller=caller,
                    argv=record['worker_argv'], cwd=spec.cwd, title=spec.title, type='tab')
        files.save('launch.json', {'status': 'uncertain', 'attempted_at': manager.now()})
        native = client.execute('pane.open', body, record['run_id'])
        if native['state'] != 'accepted':
            raise cli.SessionError('guarded tab launch did not confirm acceptance')
        files.save('launch.json', dict(status='submitted', native_receipt=native,
                                       submitted_at=manager.now()))

    def grid(options):
        if options.grid_command == 'enabled':
            print('off')
            return 1
        elif options.grid_command == 'list':
            cli.emit(dict(capacity=session_grid.CAPACITY, grids=[]))
        else:
            raise cli.SessionError('Batty session grids require a guarded grid-placement backend')
        return 0

    session_grid.enabled = lambda: False
    manager._plan = plan
    panes.submit = submit
    cli.grid = grid
    return cli.main(args)
