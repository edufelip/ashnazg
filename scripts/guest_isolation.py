"""Device-side private state markers for two disposable, headless test guests."""
import argparse
import json
from pathlib import Path
import re
import secrets
import time

from .agent_session_benchmark import PACKAGE
from .benchmark import NoActiveWindow, mcp_snapshot_payload
from .ci_emulator import focused_application_window
from .metro_pair import pair_lease, require
from .suite_io import MIB, persist, read, sha

PREFIX = PACKAGE + ':id/guest_isolation_'
ACTIVITY = PACKAGE + '/.GuestIsolationActivity'
STATES = ('empty', 'foreign', 'all_match', 'incomplete')


def observation(snapshot, epochs):
    require(not any(epoch in json.dumps(snapshot) for epoch in epochs), 'private marker visible in UI')
    if snapshot.get('truncated') is not False:
        return None
    names = [n.get('testId') for n in snapshot.get('nodes', [])]
    if any(names.count(PREFIX + name) != 1 for name in ('seed', 'clear', 'inspect', 'status')):
        return None
    value, = [n.get('text') for n in snapshot['nodes'] if n.get('testId') == PREFIX + 'status']
    require(value in STATES, 'unrecognized marker status')
    return value


def wait(guest, epochs, expected):
    end = time.monotonic() + 10
    value = None
    while time.monotonic() < end:
        try:
            value = observation(guest.snapshot(), epochs)
        except NoActiveWindow:
            guest._check()
            time.sleep(.1)
            continue
        if value == expected:
            window = focused_application_window(guest.command('shell', 'dumpsys', 'input'))
            if window and re.fullmatch(r'[0-9a-fA-F]+ ' + re.escape(PACKAGE) + r'/\S*GuestIsolationActivity', window):
                return
        time.sleep(0.1)
    raise RuntimeError(f'expected {expected}, observed {value}')


def exercise(guests):
    a, b = guests
    epochs = [secrets.token_hex(16), secrets.token_hex(16)]
    require(epochs[0] != epochs[1], 'marker epochs overlap')
    log = []

    def launch(guest, index, expected):
        guest.command('shell', 'am', 'start', '-W', '-n', ACTIVITY, '--es', 'epoch', epochs[index])
        wait(guest, epochs, expected)

    def press(guest, action, before, after):
        wait(guest, epochs, before)
        guest._check()
        result = mcp_snapshot_payload(guest.mcp.call_tool(
            'ui_act', {'action': 'tap', 'target': {'testId': PREFIX + action}}))
        guest._check()
        require(result.get('dispatch', {}).get('outcome') == 'accepted', 'unconfirmed fixture input')
        wait(guest, epochs, after)
        log.append({'guest': guests.index(guest), 'action': action, 'observed': after})

    def clean(guest, index):
        launch(guest, index, 'all_match')
        press(guest, 'clear', 'all_match', 'empty')
        press(guest, 'inspect', 'empty', 'empty')

    launch(a, 0, 'empty')
    launch(b, 1, 'empty')
    press(a, 'seed', 'empty', 'all_match')
    press(b, 'inspect', 'empty', 'empty')
    press(b, 'seed', 'empty', 'all_match')
    press(a, 'inspect', 'all_match', 'all_match')
    # Give each app the other epoch. A foreign clear must leave every
    # owned marker intact. Then recreate the activity and check persistence.
    for index, guest in enumerate(guests):
        launch(guest, 1-index, 'foreign')
        press(guest, 'clear', 'foreign', 'foreign')
        guest.command('shell', 'am', 'force-stop', PACKAGE)
        launch(guest, index, 'all_match')
        press(guest, 'inspect', 'all_match', 'all_match')
    clean(a, 0)
    press(b, 'inspect', 'all_match', 'all_match')
    clean(b, 1)
    return log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serials', required=True, nargs=2)
    parser.add_argument('--headless-without-clipboard-sync', required=True, action='store_true')
    for name in ('binary', 'agent', 'fixture', 'output'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(mode=0o700, exist_ok=False)

    def pins():
        return {k: sha(read(getattr(args, k), 128*MIB)) for k in ('agent', 'fixture', 'binary')}
    before = pins()
    with pair_lease(args) as guests:
        actions = exercise(guests)
        require(before == pins(), 'fixture changed')
    result = dict(schema=1, scope='Two disposable headless API 35 Android fixtures',
                  channels=['private_file', 'synthetic_account', 'preferences', 'mock_token', 'clipboard'],
                  sha256=before, actions=actions, distinct_boots=True, distinct_leases=True,
                  distinct_agent_tokens=True, verified_releases=2, own_markers_cleared=2,
                  foreign_clear_refused=2, observed_after_activity_restart=2)
    persist(args.output / 'report.json', (json.dumps(result, indent=2, sort_keys=True)+'\n').encode())


if __name__ == '__main__':
    main()
