"""Run the signed Meer DEV app against its own isolated test servers on an empty emulator.

For a trusted, unmodified app checkout with its installed dependencies only. The
harness never connects to a production API, signs in a real account, or takes
over an existing app installation. It publishes only allowlisted observations.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import http.client
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import traceback
from urllib.parse import quote

from .android_ladder import _source_digest
from .benchmark import mcp_snapshot_payload
from .ci_emulator import focused_application_window
from .harness import artifact_apks
from .integration import IntegrationFailure
from .suite_android import AndroidWorker

PACKAGE = "com.edufelip.meer.dev"
ROOT = Path(__file__).resolve().parents[1]


class JourneyError(RuntimeError):
    pass


async def _relay(local, reader, writer):
    """Only relay connections to the two fixed private service sockets."""
    peer = None
    try:
        source, peer = await asyncio.open_unix_connection(str(local))

        async def copy(src, dest):
            while block := await asyncio.wait_for(src.read(65536), timeout=180):
                dest.write(block)
                await dest.drain()
            if dest.can_write_eof():
                dest.write_eof()

        await asyncio.gather(copy(reader, peer), copy(source, writer))
    except (OSError, asyncio.TimeoutError):
        pass
    finally:
        writer.close()
        if peer:
            peer.close()


def _healthy(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", path, headers={"Connection": "close"})
        response = conn.getresponse()
        body = response.read(4096)
        if response.status != 200:
            return False
        return (json.loads(body).get("ok") is True if path == "/health"
                else body.strip() == b"packager-status:running")
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


@contextlib.asynccontextmanager
async def services(app: Path, out: Path):
    app = app.resolve(strict=True)
    for part in ("node_modules/expo/bin/cli", "mock-server/server.js", "package.json"):
        if not (app / part).is_file():
            raise JourneyError("the staged Meer application is incomplete")
    if not shutil.which("bwrap") or not shutil.which("node"):
        raise JourneyError("Linux bubblewrap and the project's Node toolchain are required")
    with tempfile.TemporaryDirectory(prefix="az-services-") as tmp, (out / "services.log").open("xb") as logs:
        directory = Path(tmp)
        for folder in ("home", "expo", "cache", "styles"):
            (directory / folder).mkdir(mode=0o700)
        listeners = []
        child = None
        try:
            for name in ("metro", "api"):
                socket = directory / (name + ".sock")
                listeners.append(await asyncio.start_server(
                    lambda r, w, address=socket: _relay(address, r, w), "127.0.0.1", 0, backlog=32))
            ports = [listener.sockets[0].getsockname()[1] for listener in listeners]
            node = Path(shutil.which("node")).resolve()
            env = {"PATH": str(node.parent) + ":/usr/bin:/bin", "HOME": str(directory / "home"),
                   "LANG": "C.UTF-8", "CI": "1", "NODE_ENV": "development",
                   "EXPO_OFFLINE": "1", "EXPO_NO_TELEMETRY": "1", "EXPO_NO_DOTENV": "1"}
            child = await asyncio.create_subprocess_exec(
                "bwrap", "--die-with-parent", "--unshare-net", "--unshare-pid", "--ro-bind", "/", "/",
                "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--bind", tmp, tmp,
                "--bind", str(directory / "expo"), str(app / ".expo"),
                "--bind", str(directory / "cache"), str(app / "node_modules/.cache"),
                "--bind", str(directory / "styles"), str(app / "node_modules/react-native-css-interop/.cache"),
                "--chdir", str(app), str(node), str(Path(__file__).with_name("meer_fixture_services.cjs").resolve()),
                tmp, *map(str, ports), stdin=subprocess.DEVNULL, stdout=logs, stderr=logs, env=env)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if child.returncode is not None:
                    raise JourneyError("a private service exited during startup")
                if (await asyncio.to_thread(_healthy, ports[0], "/status") and
                        await asyncio.to_thread(_healthy, ports[1], "/health")):
                    yield ports[0], directory / "observations.json"
                    break
                await asyncio.sleep(0.5)
            else:
                raise JourneyError("private Metro and mock server readiness timed out")
        finally:
            for listener in listeners:
                listener.close()
                await listener.wait_closed()
            if child is not None and child.returncode is None:
                child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), timeout=10)
                except asyncio.TimeoutError:
                    child.kill()
                    await child.wait()


def _file_digest(path: Path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 512 * 1024**2:
        raise JourneyError("invalid APK input")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def _preflight(binary, apk, approved):
    if not re.fullmatch("[0-9a-f]{64}", approved) or _file_digest(apk) != approved:
        raise JourneyError("APK digest differs from approval")
    result = subprocess.run([binary, "apk-doctor", "--json", str(apk.resolve())],
                            capture_output=True, timeout=60, check=True)
    report = json.loads(result.stdout)
    if (report.get("sha256") != approved or report.get("package") != PACKAGE
            or report.get("debuggable") is not True or "x86_64" not in report.get("abis", [])):
        raise JourneyError("requires the approved x86_64 Meer DEV debug application")
    return report["version_name"]


class MeerRun(AndroidWorker):
    def __init__(self, binary, serial, observations, output, receipt):
        super().__init__(binary, serial, artifact_apks(ROOT), {"api": 35, "abi": "x86_64"})
        self.observations, self.out, self.report = observations, output, receipt

    def command(self, *args, **kwargs):
        self._check()
        if self._boot_id() != self.boot_id:
            raise JourneyError("emulator changed")
        result = self.device.adb_cmd(*args, **kwargs)
        self._check()
        if self._boot_id() != self.boot_id:
            raise JourneyError("emulator changed during command")
        return result.stdout

    def installed(self):
        lines = self.command("shell", "pm", "list", "packages", "-u", PACKAGE).splitlines()
        if any(not line.startswith("package:") for line in lines):
            raise JourneyError("unexpected package manager response")
        return f"package:{PACKAGE}" in lines

    def installed_match(self, expected):
        lines = self.command("shell", "pm", "path", PACKAGE).splitlines()
        if len(lines) != 1 or not re.fullmatch(r"package:/data/app/[A-Za-z0-9_./=~+-]+/base\.apk", lines[0]):
            return False
        path = lines[0].removeprefix("package:")
        checksum = self.command("shell", "sha256sum", path, timeout=30).split()
        return checksum == [expected, path]

    def focused(self):
        window = focused_application_window(self.command("shell", "dumpsys", "input", timeout=10))
        return bool(window and re.fullmatch(r"[0-9a-fA-F]+ " + re.escape(PACKAGE) + r"/\S+", window))

    def snapshot(self):
        self._check()
        value = mcp_snapshot_payload(self.mcp.call_tool("ui_snapshot", {}))
        self._check()
        return value

    def act(self, action, target=None, value=None):
        if not self.focused():
            raise JourneyError("Meer did not own the focused window")
        self._dispatch(action, target, value)

    def _dispatch(self, action, target, value=None):
        params = {"action": action}
        if target is not None:
            params["target"] = target
        if value is not None:
            params["text"] = value
        self._check()
        response = mcp_snapshot_payload(self.mcp.call_tool("ui_act", params))
        self._check()
        if response.get("dispatch", {}).get("outcome") != "accepted":
            raise JourneyError("unconfirmed input, refusing to replay")
        snap = response.get("snapshot")
        nodes = snap.get("nodes") if isinstance(snap, dict) else None
        if (not isinstance(nodes, list) or any(not isinstance(n, dict) for n in nodes)
                or snap.get("truncated") is not False
                or (target and sum(all(n.get(k) == v for k, v in target.items()) for n in nodes) > 1)):
            raise JourneyError("ambiguous action observation, refusing to replay")
        self.report["accepted_actions"] += 1

    def decline_notifications(self, snapshot):
        """Handle only the API 35 permission controller for this fresh DEV install."""
        if (self.report.get("stage") != "mock_login" or not self.report.get("verified_install")
                or self.report.get("notification_denied") or snapshot.get("truncated") is not False
                or self.observed().get("mock_login") != 1):
            return False
        nodes = snapshot["nodes"]
        question = "Allow GuiaBrechó Dev to send you notifications?"
        labels = [" ".join(str(n.get("text", "")).replace("\u2068", "").replace("\u2069", "").split())
                  for n in nodes]
        denial = [n for n in nodes if n.get("text") in ("Don’t allow", "Don't allow")
                  and n.get("enabled") is True and n.get("clickable") is True]
        if labels.count(question) != 1 or len(denial) != 1:
            return False
        window = focused_application_window(self.command("shell", "dumpsys", "input", timeout=10))
        if not window or not re.fullmatch(
                r"[a-fA-F0-9]+ com\.(?:google\.)?android\.permissioncontroller/"
                r"(?:com\.android\.permissioncontroller)?\.permission\.ui\.GrantPermissionsActivity", window):
            raise JourneyError("notification prompt not owned by the Android permission controller")
        self._dispatch("tap", {"text": denial[0]["text"]})
        self.report["notification_denied"] = True
        return True

    def observed(self):
        raw = json.loads(self.observations.read_bytes())
        return {key: raw[key] for key in ("bundle", "mock_login", "metro_manifest",
                                          "bundle_bytes", "bundle_transport_sha256") if key in raw}

    def wait(self, names, timeout=25):
        deadline = time.monotonic() + timeout
        allowed = {"login-email-input", "login-password-input", "login-submit-button",
                   "home-search-button", "search-input", "search-back-button", "app-root"}
        while time.monotonic() < deadline:
            if self.report.get("stage") == "metro_readiness" and not self.observed().get("bundle"):
                # An Expo splash window can disappear during the manifest
                # transition. Wait for bytes from this run before querying UI.
                self._check()
                time.sleep(.4)
                continue
            try:
                snapshot = self.snapshot()
            except IntegrationFailure as exc:
                if "no active accessibility window" not in str(exc):
                    raise
                time.sleep(.4)
                continue
            nodes = snapshot.get("nodes") if isinstance(snapshot, dict) else None
            if not isinstance(nodes, list) or any(not isinstance(n, dict) for n in nodes):
                raise JourneyError("cannot check unique selectors in incomplete observation")
            if names == ("home-search-button",) and self.decline_notifications(snapshot):
                continue
            ids = [n.get("testId") for n in nodes if isinstance(n.get("testId"), str)]
            self.report["last_markers"] = sorted(allowed.intersection(ids))
            self.report["last_observation"] = {
                "complete": snapshot.get("truncated") is False, "nodes": len(nodes),
                "duplicates": sorted(name for name in allowed if ids.count(name) > 1)}
            if snapshot.get("truncated") is False and all(ids.count(name) == 1 for name in names):
                self.report["last_observation"]["focused"] = self.focused()
                if self.report["last_observation"]["focused"]:
                    return snapshot
            time.sleep(.4)
        raise JourneyError("required unique selectors were not observed")

    def checkpoint(self, name, snapshot):
        self._check()
        png = self.mcp.screenshot("png")
        if not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise JourneyError("screenshot unavailable")
        self._check()
        (self.out / (name + ".png")).write_bytes(png)
        self.report["checkpoints"].append({"name": name, "snapshot_id": snapshot["snapshotId"],
                                           "frame_sha256": hashlib.sha256(png).hexdigest()})

    def journey(self, port):
        self.report["stage"] = "expo_launch"
        url = "exp+meer://expo-development-client/?url=" + quote(
            f"http://10.0.2.2:{port}/?disableOnboarding=1", safe="")
        self.command("shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                     "-d", url, "-p", PACKAGE, timeout=60)
        self.report["stage"] = "metro_readiness"
        login = self.wait(("login-email-input", "login-password-input", "login-submit-button"), 150)
        observed = self.observed()
        if type(observed.get("bundle")) is not int or observed["bundle"] < 1:
            raise JourneyError("no completed Metro bundle on the assigned server")
        if type(observed.get("mock_login")) is not int or observed["mock_login"] != 0:
            raise JourneyError("missing or unexpected mock API observation before sign-in")
        if (type(observed.get("metro_manifest")) is not int or observed["metro_manifest"] < 1
                or not re.fullmatch("[a-f0-9]{64}", observed.get("bundle_transport_sha256", ""))
                or type(observed.get("bundle_bytes")) is not int or observed["bundle_bytes"] < 1):
            raise JourneyError("missing Expo manifest or bundle fingerprint")
        self.checkpoint("login", login)
        self.report["stage"] = "mock_login"
        # Disposable values. The local mock accepts synthetic sign-ins and never
        # forwards credentials. Nothing from the login form enters a recording.
        self.act("type", {"testId": "login-email-input"}, "ashnazg@example.invalid")
        self.act("type", {"testId": "login-password-input"}, "Az9!" + secrets.token_hex(8))
        if "mInputShown=true" in self.command("shell", "dumpsys", "input_method"):
            self.act("back")
        self.wait(("login-submit-button",))
        if self.observed().get("mock_login") != 0:
            raise JourneyError("unexpected mock sign-in before dispatch")
        self.act("tap", {"testId": "login-submit-button"})
        home = self.wait(("home-search-button",), 45)
        if self.observed().get("mock_login") != 1:
            raise JourneyError("expected one mock sign-in response")
        self.checkpoint("mock_login", home)
        self.report["stage"] = "search"
        self.act("tap", {"testId": "home-search-button"})
        self.checkpoint("search", self.wait(("search-input", "search-back-button")))
        self.report["stage"] = "home"
        self.act("tap", {"testId": "search-back-button"})
        self.checkpoint("home", self.wait(("home-search-button",)))
        self.report["stage"] = "cleanup"

    def run(self, port, apk, approved):
        owned = False
        self.report["stage"] = "admission"
        try:
            self.acquire(0, {"locks": []})
            self.report["stage"] = "preflight"
            try:
                self._start()
            except Exception:
                self.report["setup_stage"] = self.stage
                raise
            if self.installed():
                raise JourneyError("existing Meer installation preserved")
            if _file_digest(apk) != approved:
                raise JourneyError("changed APK")
            self.report["stage"] = "install"
            result = self.command("install", str(apk.resolve()), timeout=180)
            if "Success" not in result.splitlines() or not self.installed_match(approved):
                raise JourneyError("unable to verify installed build")
            owned = True
            self.report["verified_install"] = True
            self.journey(port)
        finally:
            try:
                if owned:
                    if not self.installed_match(approved):
                        raise JourneyError("installed build changed before cleanup")
                    self.command("uninstall", PACKAGE)
                    if self.installed():
                        raise JourneyError("could not confirm app removal")
                    self.report["verified_uninstall"] = True
            finally:
                self.report["verified_release"] = self.release()
                self.report["observed"] = self.observed()
                if getattr(self, "lease", None):
                    status = self.normalized_status()
                    if status is not None:
                        (self.out / "session-status.json").write_text(json.dumps(status, sort_keys=True) + "\n")
        if not self.report["verified_release"]:
            raise JourneyError("unverified session cleanup")


async def verify(app_root: Path, apk: Path, sha256: str, binary: str, serial: str, output: Path,
                 source_sha256: str):
    if not re.fullmatch("emulator-[0-9]{4,5}", serial):
        raise JourneyError("an explicit dedicated emulator is required")
    if output.resolve().is_relative_to(app_root.resolve()):
        raise JourneyError("keep journey output outside the application checkout")
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    receipt = {"schema": 1, "backend": "adb", "mode": "relaunch", "status": "incomplete",
               "stage": "artifact", "package": PACKAGE, "accepted_actions": 0, "checkpoints": [],
               "verified_install": False, "verified_uninstall": False, "verified_release": False,
               "services": "local_test_double", "map": "disabled"}
    try:
        receipt["version"] = _preflight(binary, apk, sha256)
        receipt["apk_sha256"] = sha256
        receipt["stage"] = "source"
        receipt["source_before"] = _source_digest(app_root)
        if not re.fullmatch("[a-f0-9]{64}", source_sha256) or receipt["source_before"] != source_sha256:
            raise JourneyError("source differs from the approved worktree")
        receipt["stage"] = "services"
        try:
            async with services(app_root, output) as (port, observations):
                runner = MeerRun(binary, serial, observations, output, receipt)
                await asyncio.to_thread(runner.run, port, apk, sha256)
        finally:
            receipt["source_after"] = _source_digest(app_root)
            if receipt["source_after"] != source_sha256:
                raise JourneyError("application source changed during the run")
        receipt.update(status="passed", stage="complete")
    except Exception as exc:
        # Platform tools and MCP errors may include command lines or view text.
        receipt["failure"] = type(exc).__name__
        frames = [f for f in traceback.extract_tb(exc.__traceback__)
                  if Path(f.filename).parent == ROOT / "scripts"]
        if frames:
            receipt["failure_location"] = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}"
        if isinstance(exc, JourneyError):
            receipt["reason"] = str(exc)
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root", type=Path, required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--binary", default=str(ROOT / "target/release/ashnazg"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = asyncio.run(verify(**vars(args)))
    except (JourneyError, OSError) as exc:
        parser.error(f"cannot initialize a private journey ({type(exc).__name__})")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
