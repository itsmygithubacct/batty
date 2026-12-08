#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Provide the pinned composer verifier with epoch-guarded Batty screen and input."""
import hashlib
import json
import os
from pathlib import Path

import agent_control
import agent_delivery
from local_process import process_info, process_stat


class DeliveryClient:
    def __init__(self, native, expected, target):
        self.native = native
        context = native.context(target)
        self.source = context['caller']
        if not self.source or not expected or context['target'] != expected:
            raise agent_control.ControlError('stale or unavailable native delivery identity')
        self.caller = self.source['pane_id']
        if target == self.caller:
            raise agent_control.ControlError('refusing input into the controlling pane')
        self.expected = expected
        self.target = target
        # The upstream ledger keys its files by connection and a hex target token.
        # Bind that internal token to the entire observed native identity.
        self.token = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
        self.command = ['--to', native.path]
        self.deadline = float('inf')

    def pane(self):
        self.native.deadline = self.deadline
        panes = self.native.snapshot()
        pane = self.native._select(panes, self.target)
        if self.native.origin['identity'] != self.source or pane['identity'] != self.expected:
            raise agent_control.ControlError('native delivery identity changed')
        self.native._live(self.native.origin)
        self.native._live(pane)
        return pane

    def resolve(self, pane_id, expected, input_target=True):
        if pane_id != self.target or expected != self.token:
            raise agent_control.ControlError('unexpected delivery target')
        pane = self.pane()
        foreground = process_stat(pane['pid'])[1]
        proc = process_info(foreground, self.expected['owner_pid'])
        return {**pane, 'tab_id': pane['tab'], 'tab_title': pane.get('page_title', ''),
                'os_window_id': pane['window'], 'columns': pane['cols'], 'lines': pane['rows'],
                'foreground_processes': [{'pid': foreground, 'cmdline': proc['cmdline']}]}

    def run(self, args):
        if args != ['get-text', '--match', 'env:KITTY_PTY_BROKER_SESSION=' + self.token,
                    '--extent', 'screen', '--ansi']:
            raise agent_control.ControlError('unexpected delivery screen request')
        return self.native._guard('dump', self.pane(), bytes([2 | 4]), raw=True)

    def input(self, pane, expected, payload):
        if pane != self.target or expected != self.token or not 0 < len(payload) <= 1024:
            raise agent_control.ControlError('unexpected delivery input')
        return self.native._guard('send', self.pane(), payload)


def deliver(native, args):
    client = DeliveryClient(native, args.expect_identity, args.pane)
    args.expect_broker = client.token
    # Bind the upstream receipt and optional envelope directories to Batty state.
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    os.environ['XDG_STATE_HOME'] = str(state / 'batty')
    return agent_delivery.deliver(client, args)
