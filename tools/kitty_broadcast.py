#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Send terminal input from a broadcast overlay to the other panes on its page."""
import os
import sys
import termios
import tty

from control import request
from kilix_remote import self_pane


def main(endpoint, tab):
    own = self_pane(request(endpoint, 'list')['panes'], endpoint)['id']
    print('Broadcast to this page. Press Ctrl+D to finish.', flush=True)
    original = termios.tcgetattr(0)
    try:
        tty.setraw(0)
        while True:
            data = os.read(0, 4096)
            message, done, _ = data.partition(b'\x04')
            if message:
                for pane in request(endpoint, 'list')['panes']:
                    if (pane['tab'] == tab and pane['id'] != own and not pane['observe']
                            and pane['exit_status'] is None):
                        request(endpoint, 'send', pane['id'], message)
            if done or not data:
                break
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, original)


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]))
