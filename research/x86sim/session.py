"""One private interactive x86Sim session. Run through ashnazg x86sim session."""
import argparse
import fcntl
import json
import os
import re
from pathlib import Path
import secrets
import signal
import sys
import subprocess
from urllib.parse import urlsplit

from journey import _visible_matches
from trial import Trial, check_host, foreground, helper_processes, interrupt, wait_for_dev_api, write
from verify_app import verify_app


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("start").add_argument("--app", type=Path)
    sub.add_parser("install").add_argument("app", type=Path)
    sub.add_parser("launch").add_argument("--target", help="wait for a visible test ID")
    for action in ("stop", "status", "tree"):
        sub.add_parser(action)
    for action, field in (("tap-id", "identifier"), ("type", "text"), ("key", "key"),
                          ("screenshot", "path"), ("openurl", "url")):
        sub.add_parser(action).add_argument(field)
    for action, coords in (("tap", ("x", "y")), ("swipe", ("x1", "y1", "x2", "y2", "ms"))):
        command = sub.add_parser(action, help="coordinates in framebuffer pixels")
        for field in coords:
            command.add_argument(field, type=int)
    return p


def save(t):
    path = t.out / "result.json"
    t.report["helpers"] = sorted(t.helpers)
    write(path, t.report)


def attach(root, *, stopping=False):
    marker = root / "interactive.json"
    if not marker.is_file() or marker.is_symlink():
        raise RuntimeError("no recorded interactive session")
    owner = json.loads(marker.read_text())
    t = Trial.resume(root, owner["name"])
    proof = t.device / ".ashnazg-owner"
    scope = t.report.get("scope")
    if scope:
        if not re.fullmatch(r"x86sim-\d+\.scope", scope):
            raise RuntimeError("invalid recorded scope")
        group = subprocess.check_output(
            ["systemctl", "--user", "show", scope, "-p", "ControlGroup", "--value"],
            text=True, timeout=5).strip()
        if group and group.endswith("/x86sim.slice/" + scope):
            t.scopes.add(Path("/sys/fs/cgroup") / group.lstrip("/"))
    t.helpers = {pid: t.state for pid in t.report.get("helpers", [])}
    t.helpers.update({pid: t.state for pid in helper_processes(t.state)})
    if stopping and not os.path.lexists(t.device):
        # A previous stop may have deleted the device but failed final verification.
        return t
    if (t.device.is_symlink() or proof.is_symlink() or not proof.is_file()
            or not owner.get("nonce") or proof.read_text() != owner["nonce"]):
        raise RuntimeError("private device ownership changed")
    return t


def install(t, app):
    app = app.resolve(strict=True)
    info = verify_app(app)
    if not info["valid"] or not info.get("bundle_id"):
        raise ValueError("expected an arm64 iOS simulator application")
    bundle = info["bundle_id"]
    t.install(app, bundle)
    t.report["bundle"] = bundle
    save(t)


def launch(t, target):
    bundle = t.report.get("bundle")
    if not bundle:
        raise ValueError("install an app first")
    if bundle == "com.edufelip.meer.dev":
        t.report["dev_health"] = wait_for_dev_api(t.sample)
    if target:
        t.launch(bundle, target)
    else:
        t.phone("launch", "--oslog", bundle, timeout=260)
        t.wait(lambda: foreground(t.query("app-state", bundle), bundle), 90, "foreground app")
    save(t)


def stop(t, marker):
    try:
        t.save_diagnostics()
    finally:
        t.cleanup()
        t.report["result"] = "stopped"
        save(t)
        marker.unlink(missing_ok=True)


def start(root, app):
    marker = root / "interactive.json"
    if os.path.lexists(marker):
        raise RuntimeError("session already recorded")
    t = Trial(root)
    check_host(json.loads(t.command("check", "--json", timeout=90, accept=(0, 1))))
    if any(os.path.lexists(p) for p in (t.device, t.state, t.prefix)):
        raise RuntimeError("device name collision")
    try:
        t.command("device", "create", "--model", "iPhone 17 Pro", t.name, timeout=180)
        nonce = secrets.token_hex(32)
        with (t.device / ".ashnazg-owner").open("x") as proof:
            proof.write(nonce)
        t.report.update(result="interactive", started_at=t.start)
        save(t)
        write(marker, {"name": t.name, "nonce": nonce})
        t.boot()
        if app:
            install(t, app)
            launch(t, None)
        save(t)
        print(t.name, "ready")
    except BaseException:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if marker.exists() or t.device.exists():
            stop(t, marker)
        raise


def dispatch(root, args):
    action = args.action
    if action == "start":
        return start(root, args.app)
    marker = root / "interactive.json"
    if action == "stop" and not os.path.lexists(marker):
        return
    t = attach(root, stopping=action == "stop")
    if action == "stop":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        return stop(t, marker)
    if action == "status":
        devices = json.loads(t.command("device", "list", "--json"))["phones"]
        phone = next((d for d in devices if d["name"] == t.name), None)
        if not phone:
            raise RuntimeError("recorded device missing")
        print(json.dumps(phone))
    elif action == "install":
        install(t, args.app)
    elif action == "launch":
        launch(t, args.target)
    elif action == "tree":
        print(json.dumps(t.query("snapshot")))
    elif action == "tap-id":
        bundle = t.report.get("bundle")
        if not bundle:
            raise ValueError("install an app first")
        matches = _visible_matches(t.query("snapshot"), bundle, args.identifier)
        if len(matches) != 1 or not matches[0].get("ref"):
            raise RuntimeError("expected exactly one visible app target")
        t.phone("tap", matches[0]["ref"])
    elif action in ("tap", "swipe"):
        coords = [args.x, args.y] if action == "tap" else [args.x1, args.y1, args.x2, args.y2, args.ms]
        if min(coords) < 0 or max(coords) > 16384 or (action == "swipe" and not 1 <= args.ms <= 10000):
            raise ValueError("invalid pixels or gesture duration")
        t.phone(action, *map(str, coords))
    elif action == "openurl":
        if not urlsplit(args.url).scheme:
            raise ValueError("expected an absolute URL")
        t.phone("openurl", args.url)
    elif action == "screenshot":
        path = Path(args.path).absolute()
        if os.path.lexists(path):
            raise ValueError("screenshot destination already exists")
        t.phone("screenshot", str(path))
        if not path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("missing PNG screenshot")
    else:
        t.phone(action, args.text if action == "type" else args.key)


def main():
    args = parser().parse_args()
    root = Path(os.environ["X86SIM_TRIAL_ROOT"]).resolve(strict=True)
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupt)
    with (root / "trial.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another x86Sim command owns this root") from None
        dispatch(root, args)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as error:
        sys.exit(str(error))
