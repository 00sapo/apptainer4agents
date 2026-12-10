#!/usr/bin/env python3
"""Ask the host broker to open a prompt in the approved host editor.

Pi starts this script as its external editor, inside the sandbox. It can ask
for one thing: the frozen host editor, already approved for this session, on
the prompt file Pi passes as its only argument. The executable, its arguments
and the approval decision all live in the host broker; this script cannot
choose or add any of them.
"""
import json
import os
import socket
import sys

ENDPOINT = '/run/a4a-host/broker.sock'
MISSING = ('the host editor was not approved for this session; restart a4a run '
           'and allow it, or edit inside the sandbox')


def edit(path, key, endpoint=ENDPOINT):
    """Return a failure message, or None when the host editor saved the prompt."""
    if not key:
        return MISSING
    request = json.dumps({'action': 'edit', 'key': key, 'path': path}) + '\n'
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(endpoint)
        connection.sendall(request.encode())
        reply = b''
        while True:
            chunk = connection.recv(4096)
            if not chunk:
                break
            reply += chunk
    result = json.loads(reply or b'{}')
    if result.get('error'):
        return str(result['error'])
    if result.get('exit_code') != 0:
        return f"the host editor exited with code {result['exit_code']}; prompt unchanged"
    if not result.get('changed'):
        return 'the host editor closed without changes'
    return None


def main(argv):
    if len(argv) != 1:
        print('a4a-editor: expected exactly one prompt file', file=sys.stderr)
        return 2
    try:
        error = edit(argv[0], os.environ.get('A4A_EDITOR_KEY', ''))
    except (OSError, ValueError) as exc:
        error = f'cannot reach the host broker: {exc}'
    if error:
        print(f'a4a-editor: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
