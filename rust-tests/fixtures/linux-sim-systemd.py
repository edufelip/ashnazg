#!/usr/bin/python3
"""One transient unit per test state directory, with no systemd dependency."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

state = Path(os.environ["XDG_STATE_HOME"])
service = state / "fake-unit.json"
args = sys.argv[1:]


def start():
    unit_arg = next(arg for arg in args if arg.startswith("--unit="))
    unit = unit_arg.split("=", 1)[1]
    assert re.fullmatch(r"ashnazg-linux-sim-[0-9a-f]+\.service", unit), unit
    description = f"Ashnazg Linux Simulator {unit}"
    assert f"--description={description}" in args
    log = state / "ashnazg/linux-sim/session.log"
    for arg in [
        "--user", "--quiet", "--collect", "--same-dir", "--expand-environment=no",
        "--service-type=exec", "--slice=app.slice", "KillMode=mixed",
        "KillSignal=SIGINT", "TimeoutStopSec=45s", f"StandardOutput=append:{log.resolve()}",
        "StandardError=inherit",
    ]:
        assert arg in args, (arg, args)
    command = next(i for i, arg in enumerate(args) if Path(arg).name == "bash")
    assert Path(args[command + 1]) == state / "p2/run-sim.sh", args
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    with log.open("ab") as output:
        child = subprocess.Popen(
            args[command:], stdin=subprocess.DEVNULL, stdout=output,
            stderr=output, start_new_session=True,
        )
    service.write_text(json.dumps({"unit": unit, "pid": child.pid}))
    with (state / "starts").open("a") as starts:
        print(unit, file=starts)


def running(unit):
    if unit is None:
        return False
    try:
        stat = Path(f"/proc/{unit['pid']}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    # The process can exit before open (ENOENT) or during the read (ESRCH).
    except (FileNotFoundError, ProcessLookupError):
        return False


def control():
    assert "--user" in args, args
    verb = next(arg for arg in args if arg in {"show", "stop"})
    names = [arg for arg in args if arg.endswith(".service")]
    assert len(names) == 1, args
    unit = json.loads(service.read_text()) if service.exists() else None
    active = running(unit) and unit["unit"] == names[0]
    if verb == "show":
        properties = {
            "Id": names[0],
            "LoadState": "loaded" if active else "not-found",
            "ActiveState": "active" if active else "inactive",
            "SubState": "running" if active else "dead",
            "MainPID": unit["pid"] if active else 0,
            "ControlGroup": (
                f"/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
                f"/app.slice/{names[0]}" if active else ""
            ),
            "Description": f"Ashnazg Linux Simulator {names[0]}" if active else "",
            "Result": "success",
        }
        requested = []
        for i, arg in enumerate(args):
            if arg in ("-p", "--property"):
                requested.extend(args[i + 1].split(","))
            elif arg.startswith(("-p", "--property=")):
                requested.extend(arg.removeprefix("-p").removeprefix("--property=").split(","))
        for name in requested or properties:
            value = properties[name]
            print(value if "--value" in args else f"{name}={value}")
        return 0

    if (state / "fail-stop").exists():
        print("fixture stop failure", file=sys.stderr)
        return 1
    if not active:
        return 0
    # Use a pidfd so the fixture can only signal its own backend process.
    with open_pidfd(unit["pid"]) as pidfd:
        cmdline = Path(f"/proc/{unit['pid']}/cmdline").read_bytes().split(b"\0")
        assert os.fsencode(state / "p2/run-sim.sh") in cmdline, cmdline
        signal.pidfd_send_signal(pidfd, signal.SIGINT)
        deadline = time.monotonic() + 5
        while running(unit) and time.monotonic() < deadline:
            time.sleep(0.01)
        if running(unit):
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            return 1
    service.unlink()
    return 0


@contextmanager
def open_pidfd(pid):
    fd = os.pidfd_open(pid)
    try:
        yield fd
    finally:
        os.close(fd)


if Path(sys.argv[0]).name == "systemd-run":
    start()
else:
    sys.exit(control())
