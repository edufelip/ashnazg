"""Keep a transient launcher tied to its startup and optional session owner."""

import json
import os
import re
import select
import signal
import subprocess
import sys

unit, record, cli_identity, owner_identity, *argv = sys.argv[1:]


def open_identity(identity):
    pid, start = identity.split(":")
    fd = os.pidfd_open(int(pid))
    try:
        with open(f"/proc/{pid}/stat", "rb") as proc:
            fields = proc.read().rsplit(b")", 1)[1].split()
        if fields[19] != start.encode():
            raise RuntimeError("owner PID was reused")
        return fd
    except BaseException:
        os.close(fd)
        raise


def ready():
    fd = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        session = json.load(stream)
    return session["unit"] == unit and session["ready"] is True


def monitor(launcher, cli, owner):
    poller = select.poll()
    for fd in (launcher, cli, owner):
        if fd is not None:
            poller.register(fd, select.POLLIN)
    while True:
        events = dict(poller.poll())
        if any(mask & ~(select.POLLIN | select.POLLHUP) for mask in events.values()):
            raise RuntimeError("pidfd polling failed")
        if launcher in events:
            return
        if owner in events:
            raise RuntimeError("session owner exited")
        if cli in events:
            if not ready():
                raise RuntimeError("starting CLI exited before readiness")
            poller.unregister(cli)
            os.close(cli)
            cli = None


def stop_own_unit():
    uid = os.getuid()
    expected = f"/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/{unit}"
    with open("/proc/self/cgroup", encoding="utf-8") as cgroup:
        if (
            not re.fullmatch(r"ashnazg-linux-sim-[0-9a-f]{32}\.service", unit)
            or f"0::{expected}" not in cgroup.read().splitlines()
        ):
            raise RuntimeError("unexpected service cgroup")
    subprocess.run(
        ["systemctl", "--user", "--no-block", "stop", "--", unit],
        check=True,
        timeout=5,
    )


launcher = os.pidfd_open(os.getpid())
try:
    cli = open_identity(cli_identity)
    owner = open_identity(owner_identity) if owner_identity else None
except Exception as error:
    # There is no launcher to clean up yet. Exiting the service main process
    # also covers startup after the CLI or owner has already disappeared.
    sys.exit(f"cannot establish simulator ownership: {error}")

if os.fork() == 0:
    try:
        monitor(launcher, cli, owner)
    except Exception as error:
        print(f"simulator ownership ended: {error}", file=sys.stderr, flush=True)
        poller = select.poll()
        poller.register(launcher, select.POLLIN)
        try:
            stop_own_unit()
        except Exception as stop_error:
            print(f"cannot stop simulator unit: {stop_error}", file=sys.stderr, flush=True)
            signal.pidfd_send_signal(launcher, signal.SIGINT)
            # Give the launcher the same shutdown window as TimeoutStopSec.
            if not poller.poll(45_000):
                signal.pidfd_send_signal(launcher, signal.SIGKILL)
        # An accepted stop job leaves escalation to systemd.
        poller.poll()
    finally:
        os._exit(0)

# pidfd_open returns close-on-exec descriptors. Restore signals Python ignores
# so the launcher starts with the usual exec signal dispositions.
for name in ("SIGPIPE", "SIGXFZ", "SIGXFSZ"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_DFL)
os.execvp(argv[0], argv)
