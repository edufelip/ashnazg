#!/usr/bin/env python3
"""Real-device protocol and MCP acceptance checks for Ashnazg v0.1."""

from __future__ import annotations

import argparse
import base64
import json
import hashlib
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.harness import DeviceHarness, HarnessError, artifact_apks
from scripts.android_bundle_check import check_bundle

MAX_MESSAGE = 8 * 1024 * 1024
FIXTURE_LOG_TAG = "AshnazgFixture"
PREINSTALLED_PACKAGES = {"agent": "dev.ashnazg.agent", "fixture": "dev.ashnazg.fixture"}


class IntegrationFailure(RuntimeError):
    pass


def verify_preinstalled_apks(harness: DeviceHarness, agent_apk: Path, fixture_apk: Path) -> dict[str, str]:
    """Prove each expected system package resolves to bytes matching its build APK."""
    verified = {}
    for name, package, apk in (("agent", PREINSTALLED_PACKAGES["agent"], Path(agent_apk)),
                               ("fixture", PREINSTALLED_PACKAGES["fixture"], Path(fixture_apk))):
        if not apk.is_file():
            raise IntegrationFailure(f"{name} build APK is missing: {apk}")
        expected = hashlib.sha256(apk.read_bytes()).hexdigest()
        result = harness.adb_cmd("shell", "pm", "path", package)
        paths = [line.removeprefix("package:").strip() for line in result.stdout.splitlines()
                 if line.startswith("package:")]
        if len(paths) != 1 or not paths[0].startswith(("/system/", "/product/", "/system_ext/")):
            raise IntegrationFailure(f"{package} is not a preinstalled system APK")
        with tempfile.TemporaryDirectory(prefix="ashnazg-preinstalled-") as temp:
            copied = Path(temp) / f"{name}.apk"
            pulled = harness.adb_cmd("pull", paths[0], str(copied))
            if pulled.returncode != 0 or not copied.is_file():
                raise IntegrationFailure(f"could not retrieve preinstalled {package} APK for hash verification")
            actual = hashlib.sha256(copied.read_bytes()).hexdigest()
        if actual != expected:
            raise IntegrationFailure(f"preinstalled {package} APK hash does not match its build output")
        verified[name] = actual
    return verified


class RpcClient:
    def __init__(self, token: str, timeout: float = 10.0, *, local_port: int = 7777):
        self.token = token
        self.timeout = timeout
        self.sock = socket.create_connection(("127.0.0.1", local_port), timeout=timeout)
        self.file = self.sock.makefile("rb")
        self.next_id = 1
        self.last_snapshot: dict | None = None
        self.last_logs: list[dict] = []

    def send(self, method: str, params: dict | None = None, token: str | None = None,
             request_id: int | None = None) -> int:
        request_id = request_id if request_id is not None else self.next_id
        self.next_id = max(self.next_id, request_id + 1)
        payload = {"jsonrpc": "2.0", "id": request_id, "token": self.token if token is None else token,
                   "method": method, "params": params or {}}
        wire = json.dumps(payload, separators=(",", ":")).encode() + b"\n"
        if len(wire) > MAX_MESSAGE:
            raise ValueError("request is over the protocol message limit")
        self.sock.sendall(wire)
        return request_id

    def response(self, expected_id: int | None = None) -> dict:
        self.sock.settimeout(self.timeout)
        line = self.file.readline(MAX_MESSAGE + 1)
        if not line:
            raise IntegrationFailure("guest closed the RPC connection")
        if len(line) > MAX_MESSAGE:
            raise IntegrationFailure("guest response exceeded 8 MiB")
        try:
            response = json.loads(line)
        except json.JSONDecodeError as exc:
            raise IntegrationFailure(f"guest returned malformed JSON: {exc}") from exc
        if response.get("jsonrpc") != "2.0":
            raise IntegrationFailure(f"unexpected JSON-RPC envelope: {response}")
        if expected_id is not None and response.get("id") != expected_id:
            raise IntegrationFailure(f"correlation mismatch: expected {expected_id}, got {response.get('id')}")
        return response

    def call(self, method: str, params: dict | None = None) -> dict:
        request_id = self.send(method, params)
        response = self.response(request_id)
        if "error" in response:
            raise RpcFailure(response["error"], method)
        if "result" not in response:
            raise IntegrationFailure(f"response lacks result: {response}")
        result = response["result"]
        snapshot = result if method == "ui_snapshot" else result.get("snapshot") if method == "ui_act" else None
        if isinstance(snapshot, dict) and isinstance(snapshot.get("nodes"), list):
            self.last_snapshot = snapshot
        if method == "app_logs" and isinstance(result.get("lines"), list):
            params = params or {}
            self.last_logs.append({"tagFilter": params.get("tagFilter"), "sinceMs": params.get("sinceMs"),
                                   "lines": [str(line)[:1000] for line in result["lines"][:100]]})
        return result

    def close(self) -> None:
        self.file.close()
        self.sock.close()


# Raised by the agent before any input is injected.
PRE_INPUT_INVALIDATION = "stale target accessibility node was invalidated"


class RpcFailure(IntegrationFailure):
    def __init__(self, error: dict, method: str):
        self.error = error
        self.method = method
        super().__init__(f"{method}: RPC error {error.get('code')}: {error.get('message')}")


def act(client: RpcClient, params: dict) -> dict:
    try:
        result = client.call("ui_act", params)
    except RpcFailure as exc:
        raise IntegrationFailure(f"ui_act action {params.get('action', '<missing>')} failed: {exc}") from exc
    if "expect" in params:
        if result.get("dispatch", {}).get("outcome") != "accepted":
            raise IntegrationFailure("action was not confirmed as dispatched")
        if result.get("postcondition", {}).get("matched") is not True:
            raise IntegrationFailure("action did not reach its required postcondition")
    if result.get("settled") is not True or not isinstance(result.get("snapshot", {}).get("nodes"), list):
        raise IntegrationFailure(f"ui_act must return a settled fresh snapshot: {result}")
    return result["snapshot"]


def tap_marked(client: RpcClient, test_id: str, before: str, attempts: int = 3) -> tuple[dict, dict]:
    """Tap a numeric screenshot mark, recapturing only after a proven non-dispatch.

    Returns the resulting snapshot and the marked capture that selected the control.

    Numeric marks are never reacquired by the agent. If Android invalidates the
    node before input, the caller must take a new capture and choose again.
    """
    for attempt in range(attempts):
        button = find_node(client.call("ui_snapshot"), test_id=test_id)
        if button.get("text") != before:
            raise IntegrationFailure("marked control changed without a confirmed tap")
        image = client.call("ui_screenshot", {"format": "png", "somOverlay": True})
        verify_marks(image)
        if not any(mark.get("id") == button["id"] for mark in image["marks"]):
            raise IntegrationFailure("overlay marks do not include the visible control")
        try:
            target = {"id": button["id"], "snapshotId": image["snapshotId"]}
            return act(client, {"action": "tap", "target": target}), image
        except IntegrationFailure as exc:
            error = exc.__cause__.error if isinstance(exc.__cause__, RpcFailure) else {}
            if (error.get("code"), error.get("message")) != (-32602, PRE_INPUT_INVALIDATION) \
                    or attempt == attempts - 1:
                raise
    raise IntegrationFailure("marked tap requires at least one attempt")


def expect_rpc_error(client: RpcClient, method: str, params: dict | None = None,
                     *, token: str | None = None, code: int | None = None,
                     message_contains: str | None = None) -> dict:
    request_id = client.send(method, params, token=token)
    response = client.response(request_id)
    if "error" not in response:
        raise IntegrationFailure(f"expected RPC error for {method}, received {response}")
    if code is not None and response["error"].get("code") != code:
        raise IntegrationFailure(f"{method} error code should be {code}, got {response['error']}")
    if message_contains and message_contains.casefold() not in response["error"].get("message", "").casefold():
        raise IntegrationFailure(f"{method} error should mention {message_contains!r}: {response['error']}")
    return response["error"]


def find_node(snapshot: dict, *, test_id: str | None = None, text: str | None = None) -> dict:
    nodes = snapshot.get("nodes")
    if not isinstance(nodes, list):
        raise IntegrationFailure(f"ui_snapshot has no nodes list: {snapshot}")
    matches = [node for node in nodes if (test_id is None or node.get("testId") == test_id)
               and (text is None or node.get("text") == text)]
    if len(matches) != 1:
        raise IntegrationFailure(f"expected exactly one node for testId={test_id!r}, text={text!r}; got {len(matches)}")
    return matches[0]


def assert_field_text(snapshot: dict, test_id: str, expected: str) -> None:
    field = find_node(snapshot, test_id=test_id)
    actual = field.get("text", "")
    if actual != expected:
        raise IntegrationFailure(f"field {test_id!r} text mismatch: expected {expected!r}, got {actual!r}")


def assert_button_label(snapshot: dict, test_id: str, expected: str) -> None:
    button = find_node(snapshot, test_id=test_id)
    if button.get("text") == expected or button.get("contentDescription") == expected:
        return
    rect = button.get("rect")
    if not isinstance(rect, list) or len(rect) != 4:
        raise IntegrationFailure(f"button {test_id!r} has no bounds for label association")
    for node in snapshot.get("nodes", []):
        if node.get("text") != expected and node.get("contentDescription") != expected:
            continue
        child_rect = node.get("rect")
        if (isinstance(child_rect, list) and len(child_rect) == 4 and
                rect[0] <= child_rect[0] and rect[1] <= child_rect[1] and
                child_rect[2] <= rect[2] and child_rect[3] <= rect[3]):
            return
    raise IntegrationFailure(f"button {test_id!r} did not expose expected state label {expected!r}")


def wait_for_framework_ready(client: RpcClient, button_id: str, initial: str,
                             *, timeout_seconds: float = 15.0,
                             poll_interval_seconds: float = 0.3) -> dict:
    """Wait until a framework fixture exposes its enabled button and associated initial label."""
    deadline = time.monotonic() + timeout_seconds
    last_state_error = "button or initial label is not present"
    while time.monotonic() < deadline:
        # Transport/protocol failures are not readiness states and should fail immediately.
        snapshot = client.call("ui_snapshot")
        try:
            button = find_node(snapshot, test_id=button_id)
            if not button.get("enabled"):
                raise IntegrationFailure(f"button {button_id!r} is disabled")
            assert_button_label(snapshot, button_id, initial)
            return snapshot
        except IntegrationFailure as exc:
            last_state_error = str(exc)
            time.sleep(min(poll_interval_seconds, max(0.0, deadline - time.monotonic())))
    raise IntegrationFailure(
        f"framework fixture button {button_id!r} did not become ready within "
        f"{timeout_seconds:g}s: {last_state_error}")


def require_tagged_log_evidence(lines: list[str], tag: str, evidence: str) -> None:
    if not lines:
        raise IntegrationFailure(f"app_logs returned no lines for literal tag {tag!r}")
    if any(tag not in line for line in lines):
        raise IntegrationFailure(f"app_logs tagFilter {tag!r} returned a line without that literal tag")
    if not any(evidence in line for line in lines):
        raise IntegrationFailure(f"app_logs missed expected tagged evidence {evidence!r}")


def safe_snapshot(snapshot: dict) -> dict:
    """Keep useful fixture diagnostics while excluding password fields and oversized text."""
    nodes = []
    for node in snapshot.get("nodes", []):
        test_id = str(node.get("testId", ""))
        role = str(node.get("role", ""))
        password = "password" in test_id.casefold() or "password" in role.casefold()
        item = {key: node.get(key) for key in ("id", "testId", "role", "rect", "enabled", "focused", "clickable")
                if key in node and not (password and key in ("testId", "role"))}
        if not password and "text" in node:
            item["text"] = str(node["text"])[:120]
        nodes.append(item)
    return {"snapshotId": snapshot.get("snapshotId"), "nodes": nodes[:300],
            "nodes_truncated": len(nodes) > 300}


def verify_scoped_counter(client: RpcClient) -> None:
    """Check the guest's package boundary on the native fixture after two taps."""
    package = PREINSTALLED_PACKAGES["fixture"]
    if client.call("scope_foreground") != {"package": package, "scopeVersion": 1}:
        raise IntegrationFailure("missing scoped foreground capability")
    button = f"{package}:id/increment"
    tap = {"action": "tap", "target": {"testId": button}}
    wrong = "dev.ashnazg.other"
    expect_rpc_error(client, "scoped_ui_snapshot", {"package": wrong, "params": {}})
    refused = expect_rpc_error(client, "scoped_ui_act", {"package": wrong, "params": tap})
    if refused.get("data", {}).get("dispatch", {}).get("outcome") != "not_attempted":
        raise IntegrationFailure("wrong-package tap was not refused before dispatch")
    read = {"package": package, "params": {"includeInvisible": False, "trace": False}}
    assert_button_label(client.call("scoped_ui_snapshot", read), button, "Count: 2")
    result = client.call("scoped_ui_act", {"package": package, "params": {**tap, "trace": False}})
    if result.get("dispatch", {}).get("outcome") != "accepted":
        raise IntegrationFailure("scoped counter tap was not accepted")
    # Poll only the observation. A lost or late update cannot authorize another tap.
    deadline = time.monotonic() + 5
    while True:
        current = find_node(client.call("scoped_ui_snapshot", read), test_id=button)
        if current.get("text") == "Count: 3":
            return
        if current.get("text") != "Count: 2" or time.monotonic() >= deadline:
            raise IntegrationFailure("scoped counter did not increment exactly once")
        time.sleep(0.1)


def verify_rpc(client: RpcClient, artifact_dir: Path) -> list[str]:
    passed: list[str] = []
    ping = client.call("ping")
    if ping.get("version") != "0.1.0" or not isinstance(ping.get("apiLevel"), int):
        raise IntegrationFailure(f"ping contract mismatch: {ping}")
    passed.append("ping")

    first = client.call("ui_snapshot")
    count = find_node(first, text="Count: 0")
    increment = find_node(first, test_id="dev.ashnazg.fixture:id/increment")
    if not increment.get("enabled"):
        raise IntegrationFailure("fixture increment button is not enabled")
    passed.append("semantic_snapshot")
    password = find_node(first, test_id="dev.ashnazg.fixture:id/password")
    if password.get("text") or any("secret-fixture-sentinel" in str(node.get("text", "")) for node in first["nodes"]):
        raise IntegrationFailure("password snapshot exposed its secure value")
    expect_rpc_error(client, "ui_act", {"action": "type", "target": {"testId": "dev.ashnazg.fixture:id/password"},
                                         "text": "new-secret"}, message_contains="clear the password field")
    act(client, {"action": "clear", "target": {"testId": "dev.ashnazg.fixture:id/password"}})
    act(client, {"action": "type", "target": {"testId": "dev.ashnazg.fixture:id/password"}, "text": "new-secret"})
    password_after_type = client.call("ui_snapshot")
    if any(value in str(node.get("text", "")) for node in password_after_type["nodes"]
           for value in ("secret-fixture-sentinel", "new-secret")):
        raise IntegrationFailure("password snapshot returned secret text after clear and type")
    act(client, {"action": "clear", "target": {"testId": "dev.ashnazg.fixture:id/password"}})
    passed.append("password_redaction_and_clear_type")

    # Two queued messages verify a single persistent TCP connection and response correlation.
    a = client.send("ping", request_id=9101)
    b = client.send("ui_snapshot", request_id=9102)
    if client.response(a).get("result", {}).get("version") != "0.1.0":
        raise IntegrationFailure("first pipelined response was not correlated to ping")
    second = client.response(b)
    if second.get("id") != b or not isinstance(second.get("result", {}).get("nodes"), list):
        raise IntegrationFailure("second pipelined response was not correlated to ui_snapshot")
    passed.append("persistent_correlation")

    # Keyboard dismissal can briefly leave no accessibility nodes. Ask the
    # agent to wait for the exact result of this one tap, then read it back.
    tapped = act(client, {"action": "tap", "target": {"testId": "dev.ashnazg.fixture:id/increment"},
                          "expect": {"visible": {"text": "Count: 1"}, "timeoutMs": 5000}})
    find_node(tapped, text="Count: 1")
    after_tap = client.call("ui_snapshot")
    find_node(after_tap, text="Count: 1")
    passed.append("tap_and_updated_count")

    fresh_tap, image = tap_marked(client, "dev.ashnazg.fixture:id/increment", "Count: 1")
    find_node(fresh_tap, text="Count: 2")
    passed.append("screenshot_mark_freshness")

    long_pressed = act(client, {"action": "long_press", "target": {"text": "Long press target"}})
    find_node(long_pressed, text="Long press complete")
    passed.append("long_press")

    act(client, {"action": "type", "target": {"testId": "dev.ashnazg.fixture:id/input"}, "text": "Ashnazg 你好"})
    typed = client.call("ui_snapshot")
    assert_field_text(typed, "dev.ashnazg.fixture:id/input", "Ashnazg 你好")
    act(client, {"action": "clear", "target": {"testId": "dev.ashnazg.fixture:id/input"}})
    cleared = client.call("ui_snapshot")
    assert_field_text(cleared, "dev.ashnazg.fixture:id/input", "")
    passed.extend(["type_unicode", "clear"])

    scrolled = act(client, {"action": "scroll_to", "target": {"text": "Scroll target"}, "direction": "down"})
    find_node(scrolled, text="Scroll target")
    passed.append("scroll_to")

    # Confirm stale IDs are rejected after a new snapshot has been taken.
    stale = {"action": "tap", "target": {"id": count["id"], "snapshotId": first["snapshotId"]}}
    expect_rpc_error(client, "ui_act", stale, message_contains="stale")
    passed.append("stale_id_rejected")

    # Duplicate text is intentionally a valid selector shape but must not pick either node.
    expect_rpc_error(client, "ui_act", {"action": "tap", "target": {"text": "Duplicate target"}}, message_contains="ambiguous")
    passed.append("ambiguous_selector_rejected")

    act(client, {"action": "deep_link", "text": "ashnazg://fixture"})
    linked = client.call("ui_snapshot")
    if not any("Deep link" in str(node.get("text", "")) for node in linked["nodes"]):
        raise IntegrationFailure("deep link did not open the fixture route")
    backed_out = act(client, {"action": "back"})
    find_node(backed_out, text="Count: 2")
    if any(node.get("text") == "Deep link" for node in backed_out["nodes"]):
        raise IntegrationFailure("back did not return from the deep-link activity to the fixture")
    passed.extend(["back", "deep_link"])
    verify_scoped_counter(client)
    passed.append("scoped_package_refusal_and_counter_tap")

    # Literal filtering is checked with a sentinel tag, then a real nonmatching literal.
    logs = client.call("app_logs", {"tagFilter": FIXTURE_LOG_TAG, "sinceMs": 0})
    if not isinstance(logs.get("lines"), list) or not isinstance(logs.get("truncated"), bool):
        raise IntegrationFailure(f"app_logs response shape mismatch: {logs}")
    try:
        require_tagged_log_evidence(logs["lines"], FIXTURE_LOG_TAG, "count=2")
    except IntegrationFailure as exc:
        raise IntegrationFailure(f"{exc}: {logs}") from exc
    filtered = client.call("app_logs", {"tagFilter": "Ashnazg.*", "sinceMs": 0})
    if filtered.get("lines"):
        raise IntegrationFailure("app_logs tag filter was not literal or returned unrelated lines")
    recent = client.call("app_logs", {"tagFilter": FIXTURE_LOG_TAG, "sinceMs": 9_999_999_999_999})
    if recent.get("lines"):
        raise IntegrationFailure("app_logs sinceMs filtering returned only old entries")
    passed.append("logs_shape_literal_since")

    expect_rpc_error(client, "ping", token="incorrect-token")
    passed.append("authentication")
    expect_rpc_error(client, "made_up_method", code=-32601)
    expect_rpc_error(client, "ui_act", {"action": "not-real"}, code=-32602)
    passed.append("unknown_method_and_invalid_params")

    # A malformed envelope is rejected without corrupting subsequent requests on the socket.
    client.sock.sendall(b'{"jsonrpc":"1.0","id":9301,"token":"' + client.token.encode() + b'","method":"ping"}\n')
    bad = client.response(9301)
    if "error" not in bad:
        raise IntegrationFailure("malformed JSON-RPC version was accepted")
    client.call("ping")
    passed.append("malformed_envelope")

    # Oversize is checked on a separate connection since a compliant server closes it.
    with socket.create_connection(("127.0.0.1", 7777), timeout=4) as oversized:
        oversized.settimeout(4)
        try:
            oversized.sendall(b" " * (MAX_MESSAGE + 1) + b"\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        try:
            answer = oversized.recv(4096)
        except (ConnectionResetError, TimeoutError, socket.timeout) as exc:
            raise IntegrationFailure("oversized request was not rejected before the deadline") from exc
        if answer:
            try:
                error = json.loads(answer.splitlines()[0])
            except (json.JSONDecodeError, IndexError) as exc:
                raise IntegrationFailure("oversized request returned a malformed error") from exc
            if "error" not in error:
                raise IntegrationFailure("oversized request was accepted")
        elif not answer:
            # EOF is an acceptable bounded rejection. Verify another connection remains usable below.
            pass
    probe = RpcClient(client.token)
    try:
        probe.call("ping")
    finally:
        probe.close()
    passed.append("oversized_request_bounded")

    if image.get("mimeType") != "image/png":
        raise IntegrationFailure(f"PNG request returned {image.get('mimeType')!r}")
    png = base64.b64decode(image["data"], validate=True)
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise IntegrationFailure("PNG screenshot has invalid signature")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "fixture-overlay.png").write_bytes(png)
    webp = client.call("ui_screenshot", {"format": "webp", "somOverlay": False})
    webp_bytes = base64.b64decode(webp["data"], validate=True)
    if webp.get("mimeType") != "image/webp" or not webp_bytes.startswith(b"RIFF"):
        raise IntegrationFailure("WebP screenshot has invalid MIME type or RIFF signature")
    (artifact_dir / "fixture.webp").write_bytes(webp_bytes)
    passed.append("png_webp_screenshots_and_overlay_freshness")
    return passed


def verify_marks(image: dict) -> None:
    marks = image.get("marks")
    if not isinstance(marks, list) or not marks:
        raise IntegrationFailure("overlay screenshot returned no semantic marks")
    if not isinstance(image.get("snapshotId"), int):
        raise IntegrationFailure("overlay screenshot omitted its fresh snapshot ID")
    width, height = image.get("width"), image.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise IntegrationFailure("overlay screenshot omitted valid dimensions")
    for mark in marks:
        rect = mark.get("rect")
        if not isinstance(mark.get("id"), int) or not isinstance(rect, list) or len(rect) != 4:
            raise IntegrationFailure(f"overlay mark has invalid ID or geometry: {mark}")
        if not all(isinstance(v, int) for v in rect) or rect[0] >= rect[2] or rect[1] >= rect[3]:
            raise IntegrationFailure(f"overlay mark has invalid rectangle: {mark}")


def read_mcp_line(process: subprocess.Popen, timeout: float = 12.0) -> dict:
    if process.stdout is None:
        raise IntegrationFailure("MCP process stdout is unavailable")
    ready, _, _ = select.select([process.stdout], [], [], timeout)
    if not ready:
        raise IntegrationFailure("MCP server did not respond before deadline")
    line = process.stdout.readline()
    if not line:
        raise IntegrationFailure("MCP server closed stdout")
    try:
        return json.loads(line)
    except json.JSONDecodeError as exc:
        raise IntegrationFailure(f"MCP stdout included non-JSON data: {line[:200]!r}") from exc


def mcp_send(process: subprocess.Popen, message: dict, response_id: int | None = None,
             *, allow_error: bool = False) -> dict | None:
    if process.stdin is None:
        raise IntegrationFailure("MCP process stdin is unavailable")
    process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
    process.stdin.flush()
    if response_id is None:
        return None
    response = read_mcp_line(process)
    if response.get("id") != response_id:
        raise IntegrationFailure(f"MCP correlation mismatch: expected {response_id}, got {response}")
    if "error" in response and not allow_error:
        raise IntegrationFailure(f"MCP returned error: {response['error']}")
    return response


def assert_semantic_reconstruction(base: dict, delta: dict, observed: dict) -> None:
    """Compare the documented semantic projection, excluding recyclable handles and geometry."""
    def project(snapshot):
        fields = ("key", "role", "text", "enabled", "focused", "selected")
        nodes = {node["key"]: {field: node[field] for field in fields} for node in snapshot["nodes"]}
        if snapshot["truncated"] or len(nodes) != len(snapshot["nodes"]):
            raise IntegrationFailure("cannot reconstruct from a partial or ambiguous full snapshot")
        return nodes

    reconstructed = project(base)
    if delta["mode"] != "delta" or delta["baseSnapshotId"] != base["snapshotId"]:
        raise IntegrationFailure("semantic delta does not identify its base")
    for node in delta["removed"]:
        del reconstructed[node["key"]]
    for node in delta["changed"]:
        if reconstructed[node["key"]] != node["before"] or node["key"] != node["after"]["key"]:
            raise IntegrationFailure("semantic change does not match the base")
        reconstructed[node["key"]] = node["after"]
    for node in delta["added"]:
        if node["key"] in reconstructed:
            raise IntegrationFailure("semantic addition duplicated an existing node")
        reconstructed[node["key"]] = node
    if reconstructed != project(observed):
        raise IntegrationFailure("reconstructed semantic state differs from a fresh snapshot")


def verify_mcp(binary: str, harness: DeviceHarness, artifact_dir: Path, fixture_apk: Path,
               *, extensions: bool = False) -> list[str]:
    # Framework compatibility checks may leave Compose or RN in the foreground.
    # Reset to the native contract fixture before driving MCP DTOs through it.
    setup_client = RpcClient(harness.token)
    try:
        prepare_native_fixture(setup_client, harness)
    finally:
        setup_client.close()
    env = os.environ.copy()
    env.update({"ASHNAZG_TOKEN": harness.token, "ASHNAZG_AGENT_ADDR": "127.0.0.1:7777",
                "ANDROID_SERIAL": harness.serial})
    command = [binary, "mcp"] + (["--ui-extensions"] if extensions else [])
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, bufsize=1, env=env)
    try:
        init = mcp_send(process, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                            "clientInfo": {"name": "ashnazg-integration", "version": "0.1"}}}, 1)
        if not isinstance(init.get("result", {}).get("protocolVersion"), str):
            raise IntegrationFailure(f"MCP initialize did not negotiate a protocol version: {init}")
        mcp_send(process, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = mcp_send(process, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, 2)
        names = {item.get("name") for item in tools.get("result", {}).get("tools", [])}
        expected = {"ui_snapshot", "ui_act", "ui_screenshot", "app_logs", "app_install"}
        if extensions:
            expected.add("ui_wait")
        if expected != names:
            raise IntegrationFailure(f"MCP tool advertisement mismatch: {sorted(names)}")
        def call_tool(request_id: int, name: str, arguments: dict, *, allow_error: bool = False) -> dict:
            response = mcp_send(process, {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                                          "params": {"name": name, "arguments": arguments}}, request_id,
                                allow_error=allow_error)
            if not allow_error and response.get("result", {}).get("isError"):
                raise IntegrationFailure(f"MCP tool {name} returned an error: {response['result']}")
            return response

        if extensions:
            def invoke(request_id, name, args):
                return call_tool(request_id, name, args)["result"]["structuredContent"]

            button = {"testId": "dev.ashnazg.fixture:id/increment"}
            base = invoke(3, "ui_snapshot", {"maxBytes": 32768, "trace": True})
            assert_button_label(base, button["testId"], "Count: 0")
            changed = invoke(4, "ui_act", {"action": "tap", "target": button, "trace": True,
                                            "expect": {"visible": {"text": "Count: 1"}}})
            if (changed["dispatch"]["outcome"] != "accepted" or changed["settled"] is not True
                    or changed["postcondition"]["matched"] is not True or not changed["trace"]["phases"]):
                raise IntegrationFailure("extended MCP action lacks verified single dispatch")
            diff = invoke(5, "ui_snapshot", {"sinceSnapshotId": base["snapshotId"],
                                              "maxBytes": 32768, "trace": True})
            for snapshot in (base, diff):
                if (not 0 < snapshot["budget"]["usedBytes"] <= 32768 or snapshot["truncated"]
                        or snapshot["trace"]["phases"][0]["name"] != "snapshot.capture"):
                    raise IntegrationFailure("invalid budgeted MCP snapshot or trace")
            delta = diff["diff"]
            if (delta.get("mode") != "delta" or delta["baseSnapshotId"] != base["snapshotId"]
                    or not any(node["before"]["text"] == "Count: 0" and node["after"]["text"] == "Count: 1"
                               for node in delta["changed"])):
                raise IntegrationFailure("the semantic delta omitted the counter change")
            for index, value, expected_match in ((6, "Count: 1", True), (7, "Count: 2", False)):
                waited = invoke(index, "ui_wait", {"condition": "value", "target": button,
                                                    "value": value, "timeoutMs": 125})
                if waited["matched"] is not expected_match:
                    raise IntegrationFailure("MCP wait accepted a wrong value or missed the observed value")
                assert_button_label(waited["snapshot"], button["testId"], "Count: 1")
            missing = invoke(8, "ui_snapshot", {"sinceSnapshotId": 2147483647})
            if (missing["diff"]["mode"] != "full" or missing["diff"]["reason"] != "base_unavailable"
                    or missing["diff"]["recovery"] != "full" or not missing.get("nodes")):
                raise IntegrationFailure("a missing semantic base failed to recover the full snapshot")
            assert_semantic_reconstruction(base, delta, missing)
            if sum(node.get("text") == "Save" for node in missing["nodes"]) != 2:
                raise IntegrationFailure("expected two visible Save controls before the ambiguous tap")
            ambiguous = call_tool(9, "ui_act", {"action": "tap", "target": {"text": "Save"}},
                                  allow_error=True)
            if (not ("error" in ambiguous or ambiguous.get("result", {}).get("isError"))
                    or "ambiguous" not in json.dumps(ambiguous).lower()):
                error = ambiguous.get("error", {})
                raise IntegrationFailure(f"ambiguous target gave unexpected response (code {error.get('code')}, "
                                         f"message {str(error.get('message', 'no error'))[:120]})")
            panels = invoke(10, "ui_snapshot", {"maxBytes": 32768})
            if sum(node.get("text") == "Save" for node in panels["nodes"]) != 2:
                raise IntegrationFailure("ambiguous tap changed a panel or fixture is incomplete")
            scope = {"ancestor": {"testId": "dev.ashnazg.fixture:id/right_panel"}}
            saved = invoke(11, "ui_act", {"action": "tap", "target": {"text": "Save", "scope": scope},
                                          "expect": {"visible": {"text": "Saved right", "scope": scope}}})
            if saved["postcondition"]["matched"] is not True or saved["dispatch"]["outcome"] != "accepted":
                raise IntegrationFailure("failed to confirm a scoped tap on the right panel")
            update = invoke(12, "ui_snapshot", {"sinceSnapshotId": panels["snapshotId"]})["diff"]
            if (update["mode"] != "delta" or not update["removed"]
                    or not any(node["text"] == "Saved right" for node in update["added"])):
                raise IntegrationFailure("semantic delta missed replacement of a button with a label")
            final = invoke(13, "ui_snapshot", {"maxBytes": 32768})
            assert_semantic_reconstruction(panels, update, final)
            labels = [node.get("text") for node in final["nodes"]]
            if labels.count("Save") != 1 or labels.count("Saved right") != 1 or "Saved left" in labels:
                raise IntegrationFailure("scoped tap affected the wrong panel")
            small = invoke(14, "ui_snapshot", {"maxBytes": 32768, "includeInvisible": True, "trace": True})
            large = invoke(15, "ui_snapshot", {"maxBytes": 262144, "includeInvisible": True,
                                               "sinceSnapshotId": small["snapshotId"]})
            last_row = "Budget row 139 • São Paulo"
            for snapshot, cap, truncated in ((small, 32768, True), (large, 262144, False)):
                if (snapshot["truncated"] is not truncated or snapshot["budget"]["truncated"] is not truncated
                        or not 0 < snapshot["budget"]["usedBytes"] <= cap
                        or sum(n["text"] == last_row for n in snapshot["nodes"]) != int(not truncated)):
                    raise IntegrationFailure(f"unexpected long-list coverage at {cap} bytes "
                                             f"({len(snapshot['nodes'])} nodes, truncated={snapshot['truncated']})")
                assert_button_label(snapshot, button["testId"], "Count: 1")
            if large["diff"]["mode"] != "full" or large["diff"]["reason"] != "base_incomplete":
                raise IntegrationFailure("a truncated snapshot must never serve as a delta base")
            (artifact_dir / "snapshot-budgets.json").write_text(json.dumps([
                {"cap": snap["budget"]["requestedBytes"], "bytes": snap["budget"]["usedBytes"],
                 "nodes": len(snap["nodes"]), "truncated": snap["truncated"],
                 "counter_matches": 1, "last_row_matches": sum(n["text"] == last_row for n in snap["nodes"])}
                for snap in (small, large)], indent=2) + "\n")
            return ["mcp_extended_discovery", "mcp_single_tap_postcondition", "mcp_snapshot_budget",
                    "mcp_counter_delta", "mcp_wait_positive_negative", "mcp_missing_base_recovery",
                    "mcp_scoped_duplicate_buttons", "mcp_button_replacement_delta",
                    "mcp_reconstruct_semantics", "mcp_long_list_budget_recovery"]

        call_tool(3, "ui_snapshot", {})
        call_tool(4, "ui_act", {"action": "type", "target": {"testId": "dev.ashnazg.fixture:id/input"}, "text": "MCP 你好"})
        call_tool(5, "ui_act", {"action": "clear", "target": {"testId": "dev.ashnazg.fixture:id/input"}})
        call_tool(6, "ui_act", {"action": "deep_link", "text": "ashnazg://fixture"})
        call_tool(7, "ui_act", {"action": "back"})
        call_tool(8, "app_logs", {"tagFilter": "AshnazgAgent", "sinceMs": 0})
        failed_action = call_tool(10, "ui_act", {"action": "unsupported-action"}, allow_error=True)
        if "error" not in failed_action and not failed_action.get("result", {}).get("isError"):
            raise IntegrationFailure("MCP accepted an unsupported ui_act action")
        unknown_tool = call_tool(11, "not_a_real_tool", {}, allow_error=True)
        if "error" not in unknown_tool and not unknown_tool.get("result", {}).get("isError"):
            raise IntegrationFailure("MCP accepted an unknown tool name")

        called = call_tool(12, "ui_screenshot", {"format": "png"})
        content = called.get("result", {}).get("content", [])
        image_items = [item for item in content if item.get("type") == "image" and item.get("mimeType") == "image/png"]
        if not image_items:
            raise IntegrationFailure("MCP screenshot tool returned no PNG image content")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / "mcp-screenshot.png").write_bytes(base64.b64decode(image_items[0]["data"], validate=True))
        fixture_apk_path = str(fixture_apk.resolve())
        call_tool(13, "app_install", {"path": fixture_apk_path, "launch": False})
        launched = call_tool(14, "app_install", {"path": fixture_apk_path, "launch": True})
        launch_result = launched.get("result", {}).get("structuredContent")
        if not isinstance(launch_result, dict):
            raise IntegrationFailure(f"MCP app_install launch returned no structured result: {launched}")
        if launch_result.get("installed") is not True or launch_result.get("package") != "dev.ashnazg.fixture":
            raise IntegrationFailure(f"MCP app_install did not autodetect and launch the native fixture: {launch_result}")
        deadline = time.monotonic() + 15
        after_install = None
        snapshot_request_id = 15
        while time.monotonic() < deadline:
            after_install = call_tool(snapshot_request_id, "ui_snapshot", {}).get("result", {}).get("structuredContent")
            snapshot_request_id += 1
            if (isinstance(after_install, dict) and
                    any(node.get("testId") == "dev.ashnazg.fixture:id/increment" for node in after_install.get("nodes", [])) and
                    any(node.get("text") == "Count: 0" for node in after_install.get("nodes", []))):
                break
            time.sleep(0.25)
        else:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / "failure-snapshot.json").write_text(json.dumps(safe_snapshot(after_install or {}), indent=2) + "\n")
            raise IntegrationFailure(f"MCP app_install launch did not leave the fixture active within 15s: {safe_snapshot(after_install or {})}")
        cropped = call_tool(snapshot_request_id, "ui_screenshot", {
            "format": "png", "trace": True,
            "crop": {"target": {"testId": "dev.ashnazg.fixture:id/increment"}, "paddingPx": 4},
        })["result"]["content"]
        image, = (base64.b64decode(i["data"], validate=True) for i in cropped if i["type"] == "image")
        meta, = (json.loads(i["text"]) for i in cropped if i["type"] == "text")
        left, top, right, bottom = meta["cropRect"]
        if (not image.startswith(b"\x89PNG\r\n\x1a\n") or meta["frameId"] <= 0 or
                right-left != meta["width"] or bottom-top != meta["height"] or
                int.from_bytes(image[16:20], "big") != meta["width"] or
                int.from_bytes(image[20:24], "big") != meta["height"] or
                [p["name"] for p in meta["trace"]["phases"]] != ["screenshot.capture", "screenshot.encode"]):
            raise IntegrationFailure("MCP screenshot crop, frame identity or trace mismatch")
        (artifact_dir / "mcp-crop.png").write_bytes(image)
        # Imported here because the packaged suite carries this file without the PNG reader.
        from scripts.native_cli_acceptance import AcceptanceError, decode_png
        try:
            decode_png(image)  # strict: every checksum, the exact pixel count, and nothing after the end
        except AcceptanceError as exc:
            raise IntegrationFailure(f"MCP screenshot crop is not a valid PNG: {exc}") from exc
        return ["mcp_initialize_and_tools_list", "mcp_snapshot", "mcp_ui_act_type_clear_deep_link_back",
                "mcp_app_logs", "mcp_app_install_without_launch", "mcp_app_install_autodetect_and_launch",
                "mcp_invalid_action_and_unknown_tool", "mcp_screenshot_image", "mcp_crop_and_trace"]
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def verify_http_auth(binary: str, harness: DeviceHarness) -> list[str]:
    env = os.environ.copy()
    env.update({"ASHNAZG_TOKEN": harness.token, "ASHNAZG_AGENT_ADDR": "127.0.0.1:7777",
                "ASHNAZG_HTTP_TOKEN": harness.token, "ANDROID_SERIAL": harness.serial})
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    process = subprocess.Popen([binary, "mcp", "--http", f"127.0.0.1:{port}"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, env=env)
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                             "clientInfo": {"name": "ashnazg-http-auth-smoke", "version": "0.1"}}}

    def post(message: dict, *, authenticated: bool, session: str | None = None,
             version: str | None = None) -> tuple[int, dict, dict | None]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if authenticated:
            headers["Authorization"] = f"Bearer {harness.token}"
        if session:
            headers["Mcp-Session-Id"] = session
        if version:
            headers["MCP-Protocol-Version"] = version
        body = json.dumps(message, separators=(",", ":")).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=body, headers=headers, method="POST")
        try:
            response = urllib.request.urlopen(request, timeout=3)
            status, response_headers, raw = response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            status, response_headers, raw = exc.code, dict(exc.headers.items()), exc.read()
        parsed = None
        if raw:
            content_type = next((value for key, value in response_headers.items() if key.casefold() == "content-type"), "")
            if "text/event-stream" in content_type:
                data_lines = [line[5:].strip() for line in raw.decode("utf-8", "replace").splitlines() if line.startswith("data:")]
                if data_lines:
                    parsed = json.loads("\n".join(data_lines))
            else:
                parsed = json.loads(raw)
        return status, response_headers, parsed
    deadline = time.monotonic() + 12
    status = None
    last_error = None
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                output = process.stdout.read() if process.stdout else ""
                raise IntegrationFailure(f"MCP HTTP server exited early: {output[-2000:]}")
            try:
                status, _, _ = post(initialize, authenticated=False)
                break
            except (OSError, urllib.error.URLError) as exc:
                last_error = str(exc)
                time.sleep(0.2)
        if status not in (401, 403):
            raise IntegrationFailure(f"MCP HTTP without Bearer token should return 401/403, got {status}: {last_error}")
        status, headers, response = post(initialize, authenticated=True)
        if status != 200 or not response or response.get("id") != 1 or "result" not in response:
            raise IntegrationFailure(f"authenticated MCP HTTP initialize failed: status={status}, response={response}")
        protocol = response["result"].get("protocolVersion")
        session = next((value for key, value in headers.items() if key.casefold() == "mcp-session-id"), None)
        status, _, _ = post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                            authenticated=True, session=session, version=protocol)
        if status not in (200, 202, 204):
            raise IntegrationFailure(f"authenticated MCP HTTP initialized notification failed: {status}")
        status, _, listed = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                                 authenticated=True, session=session, version=protocol)
        names = {tool.get("name") for tool in (listed or {}).get("result", {}).get("tools", [])}
        if status != 200 or "ui_snapshot" not in names:
            raise IntegrationFailure(f"authenticated MCP HTTP tools/list failed: status={status}, response={listed}")
        status, _, called = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": "ui_snapshot", "arguments": {}}},
                                 authenticated=True, session=session, version=protocol)
        if status != 200 or not called or called.get("id") != 3 or called.get("result", {}).get("isError"):
            raise IntegrationFailure(f"authenticated MCP HTTP ui_snapshot failed: status={status}, response={called}")
        return ["mcp_http_rejects_unauthenticated_request", "mcp_http_authenticated_initialize_list_snapshot"]
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def bundled_preflight(binary: str, root: Path, name: str, expected_sha256: str) -> tuple[Path, dict]:
    """Require the fixture's approved digest, manifest ID and actual embedded code before installing."""
    if name not in ("hermes", "expo"):
        raise IntegrationFailure("unknown standalone framework fixture")
    apk = root / "artifacts" / "fixtures" / f"{name}.apk"
    if apk.is_symlink() or not apk.is_file():
        raise IntegrationFailure("standalone fixture is missing or linked")
    inspection = subprocess.run([binary, "apk-doctor", "--json", str(apk.absolute())],
                                capture_output=True, check=True, timeout=60)
    doctor = json.loads(inspection.stdout)
    package = f"com.ashnazg.fixture.{name}"
    if doctor.get("sha256") != expected_sha256 or doctor.get("package") != package:
        raise IntegrationFailure("unapproved standalone fixture APK or package")
    bundle = check_bundle(apk, "hermes", doctor_report=doctor, expected_package=package)
    if (set(bundle["abis"]) != set(doctor["abis"]) or not bundle["abis"]
            or sum(item["role"] == "javascript_bundle" for item in bundle["entries"]) != 1):
        raise IntegrationFailure("missing engine for an ABI or ambiguous JS entry point")
    return apk, {"package": package, "version": doctor["version_name"], "sha256": expected_sha256,
                 "bundle": bundle, "sentinel": f"ashnazg.{name}.v1"}


def assert_sentinel(snapshot: dict, expected: str) -> None:
    markers = [node.get("text") for node in snapshot["nodes"] if node.get("testId") == "bundle-sentinel"]
    if snapshot.get("truncated") is not False or markers != [expected]:
        raise IntegrationFailure("missing, stale or ambiguous runtime JS bundle marker")


def verify_framework_fixture(client: RpcClient, harness: DeviceHarness, package: str,
                             activity: str, button_id: str, initial: str, updated: str,
                             artifact_dir: Path, *, bundle: dict | None = None) -> list[str]:
    harness.adb_cmd("shell", "am", "force-stop", package)
    harness.adb_cmd("shell", "pm", "clear", package, timeout=30)
    harness.launch_fixture(package, activity)
    ready = wait_for_framework_ready(client, button_id, initial)
    if bundle is not None:
        assert_sentinel(ready, bundle["sentinel"])
        bundle["ready_snapshot_id"] = ready["snapshotId"]
    # React Native exposes both the accessible button and its Text child
    # with the same label. Wait on the button's identity and exact value.
    compose = package.endswith("compose")
    target = {"testId": button_id}
    changed = act(client, {"action": "tap", "target": target,
                           "expect": {"visible": {"text": updated} if compose else target,
                                      "timeoutMs": 5000}})
    if not compose:
        observed = client.call("ui_wait", {"condition": "value", "target": target,
                                           "value": updated, "timeoutMs": 5000})
        if observed.get("matched") is not True:
            raise IntegrationFailure("React Native button did not reach its expected value")
        changed = observed["snapshot"]
    assert_button_label(changed, button_id, updated)
    if bundle is not None:
        assert_sentinel(changed, bundle["sentinel"])
        bundle["counter_snapshot_id"] = changed["snapshotId"]
    input_id = "compose-input" if package.endswith("compose") else "rn-input"
    act(client, {"action": "type", "target": {"testId": input_id}, "text": "Framework 你好"})
    typed = client.call("ui_snapshot")
    assert_field_text(typed, input_id, "Framework 你好")
    act(client, {"action": "clear", "target": {"testId": input_id}})
    cleared = client.call("ui_snapshot")
    assert_field_text(cleared, input_id, "")
    screenshot = client.call("ui_screenshot", {"format": "png", "somOverlay": True})
    shot = base64.b64decode(screenshot["data"], validate=True)
    if screenshot.get("mimeType") != "image/png" or not shot.startswith(b"\x89PNG\r\n\x1a\n"):
        raise IntegrationFailure(f"{package} screenshot failed PNG validation")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    file_name = package.rsplit(".", 1)[1] if bundle is not None else ("compose" if compose else "react-native")
    (artifact_dir / f"{file_name}.png").write_bytes(shot)
    return [f"{package}_semantic_id", f"{package}_tap_count", f"{package}_unicode_type_clear", f"{package}_screenshot"]


def verify_compose_late_changes(client: RpcClient) -> list[str]:
    """Compose sends the agent no accessibility events. Reads and waits must still see its changes."""
    def texts(snapshot: dict) -> list[str]:
        return [node.get("text") for node in snapshot["nodes"]]

    def start(button: str = "compose-late-start", **extra) -> dict:
        return act(client, {"action": "tap", "target": {"testId": button}, **extra})

    def wait(condition: str, text: str, timeout_ms: int = 5000) -> dict:
        return client.call("ui_wait", {"condition": condition, "target": {"text": text}, "timeoutMs": timeout_ms})

    start()
    if wait("visible", "Compose late: 1")["matched"] is not True:
        raise IntegrationFailure("ui_wait missed a Compose text that appeared")
    start()
    if wait("disappeared", "Compose late: 1")["matched"] is not True:
        raise IntegrationFailure("ui_wait missed a Compose text that disappeared")

    expected = client.call("ui_act", {"action": "tap", "target": {"testId": "compose-late-start"},
                                      "expect": {"visible": {"text": "Compose late: 3"}, "timeoutMs": 5000}})
    if expected.get("postcondition", {}).get("matched") is not True:
        raise IntegrationFailure("expect missed a Compose text that appeared")

    before = start()
    if "Compose late: 3" not in texts(before):
        raise IntegrationFailure("the late change landed before the action reply")
    time.sleep(3)
    diff = client.call("ui_snapshot", {"sinceSnapshotId": before["snapshotId"]})["diff"]
    if diff.get("mode") != "delta" or "Compose late: 4" not in json.dumps(diff):
        raise IntegrationFailure("a snapshot delta missed a Compose change")
    start()
    time.sleep(3)
    if "Compose late: 5" not in texts(client.call("ui_snapshot")):
        raise IntegrationFailure("ui_snapshot returned old Compose text")

    # A native view in the same window does send an event. It must not vouch for the Compose nodes.
    start("compose-mixed-start")
    if wait("visible", "Compose late: 6")["matched"] is not True:
        raise IntegrationFailure("ui_wait missed a Compose text next to a native view")
    mixed = client.call("ui_snapshot")
    if not {"Compose late: 6", "Native late: 1"} <= set(texts(mixed)):
        raise IntegrationFailure("ui_snapshot returned old text on a mixed screen")

    # The samples of a long wait must not push the caller's delta base out of the history.
    if wait("visible", "Never shown", 2500)["matched"] is not False:
        raise IntegrationFailure("ui_wait matched a text that is not there")
    if client.call("ui_snapshot", {"sinceSnapshotId": mixed["snapshotId"]})["diff"].get("mode") != "delta":
        raise IntegrationFailure("a long wait discarded the caller's snapshot delta base")
    return ["compose_late_change_waits", "compose_late_change_expect", "compose_late_change_snapshot_and_delta",
            "compose_mixed_native_late_change", "wait_keeps_delta_base"]


def verify_compose_in_native_screen(client: RpcClient, harness: DeviceHarness) -> list[str]:
    """Plain views may be read from Android's cache. That must end as soon as Compose appears, even if it is still empty."""
    harness.launch_fixture("com.ashnazg.fixture.compose", ".HostActivity")
    for number in (1, 2):
        reply = act(client, {"action": "tap", "target": {"text": "Add Compose later"}})
        if any(node.get("text") == f"Hosted text {number}" for node in reply["nodes"]):
            raise IntegrationFailure("the hosted text landed before the action reply")
        shown = client.call("ui_wait", {"condition": "visible", "target": {"text": f"Hosted text {number}"},
                                        "timeoutMs": 5000})
        if shown["matched"] is not True:
            raise IntegrationFailure("ui_wait missed text in a Compose view that a native screen added")
        time.sleep(1.5)
        after = [node.get("text") for node in client.call("ui_snapshot")["nodes"]]
        if f"Changed text {number}" not in after:
            raise IntegrationFailure("ui_snapshot returned old text of a Compose view in a native screen")
    return ["compose_added_to_native_screen"]
def verify_taps_at_the_edge(client: RpcClient, harness: DeviceHarness) -> list[str]:
    """The middle of a target can be hidden by the end of its list or by the navigation bar. The visible part must be hit."""
    harness.launch_fixture("com.ashnazg.fixture.compose", ".EdgeActivity")
    for target, done in (("edge-row-3", "Row 3 was tapped"), ("edge-bottom", "Bottom was tapped")):
        reply = act(client, {"action": "tap", "target": {"testId": target}})
        texts = [node.get("text") for node in reply["nodes"]]
        if done not in texts:
            raise IntegrationFailure(f"a tap on the partly hidden {target} missed it: {texts}")
    return ["tap_partly_hidden_targets"]


def prepare_native_fixture(client: RpcClient, harness: DeviceHarness) -> None:
    package = "dev.ashnazg.fixture"
    harness.adb_cmd("shell", "am", "force-stop", package)
    harness.adb_cmd("shell", "pm", "clear", package, timeout=30)
    harness.launch_fixture(package, ".MainActivity")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        snapshot = client.call("ui_snapshot")
        if any(node.get("testId") == "dev.ashnazg.fixture:id/increment" for node in snapshot.get("nodes", [])):
            if any(node.get("text") == "Count: 0" for node in snapshot["nodes"]):
                return
        time.sleep(0.25)
    raise IntegrationFailure(f"native fixture did not reach its clean initial state: {safe_snapshot(client.last_snapshot or {})}")


def _run_live_session_command(command: list[str], env: dict[str, str], *, label: str,
                              timeout: float = 45.0) -> str:
    """Run a lease/explorer command without leaking credentials or child output."""
    try:
        result = subprocess.run(command, env=env, check=False, capture_output=True,
                                text=True, timeout=timeout, cwd=Path(__file__).resolve().parents[1])
    except (OSError, subprocess.SubprocessError) as exc:
        raise IntegrationFailure(f"live Android {label} could not run: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise IntegrationFailure(f"live Android {label} failed")
    return result.stdout


def _superseded_home_observation(client: RpcClient, package: str) -> str:
    """Return the older token from two consecutive scoped Home observations."""
    query = {"package": package, "params": {}}
    deadline = time.monotonic() + 15
    previous = None
    while time.monotonic() < deadline:
        try:
            snapshot = client.call("scoped_explore_snapshot", query)
        except RpcFailure as exc:
            # ReDroid can expose Home before getWindows() lists its window.
            # Only poll this read during fixture startup. Never replay a tap.
            if exc.error.get("code") != -32000 or exc.error.get("message") != "scoped operation failed":
                raise
        else:
            token = snapshot.get("observation")
            nodes = snapshot.get("nodes")
            if (not isinstance(token, str) or not token or snapshot.get("truncated") is not False
                    or not isinstance(nodes, list)):
                raise IntegrationFailure("invalid live Android startup observation")
            if any(node.get("testId") == f"{package}:id/explore_home" for node in nodes):
                if previous == token:
                    raise IntegrationFailure("guest did not issue distinct exploration observations")
                if previous is not None:
                    return previous
                previous = token
                continue
        previous = None
        time.sleep(0.25)
    raise IntegrationFailure("live Android fixture did not reach scoped Home within 15s")


def _verify_stale_exploration_refusal(client: RpcClient, package: str) -> None:
    """A superseded snapshot must fail before the accessibility click."""
    first = _superseded_home_observation(client, package)
    refused = expect_rpc_error(client, "scoped_explore_tap", {
        "package": package, "params": {"action": "tap", "observation": first,
                                      "target": {"testId": f"{package}:id/explore_open_details"}},
    })
    if refused.get("data", {}).get("dispatch", {}).get("outcome") != "not_attempted":
        raise IntegrationFailure("stale exploration tap was not refused before dispatch")


def verify_live_android_exploration(binary: str, harness: DeviceHarness, root: Path,
                                    artifact_dir: Path, *, client: RpcClient) -> dict:
    """Exercise the job's own Android fixture through a private tap-only lease."""
    package = PREINSTALLED_PACKAGES["fixture"]
    harness.launched_fixtures.add(package)
    harness.adb_cmd("shell", "am", "force-stop", package)
    harness.adb_cmd("shell", "am", "start", "-W", "-n", f"{package}/.MainActivity",
                    "--ez", "ashnazgExplore", "true", timeout=60)
    _verify_stale_exploration_refusal(client, package)

    binary = str(Path(binary).absolute())
    root = root.resolve()
    owner_id = f"live-exploration-{os.getpid()}"
    with tempfile.TemporaryDirectory(prefix="ashnazg-live-exploration-") as temporary:
        state_root = Path(temporary).resolve() / "state"
        proof_file = state_root.parent / "proof"
        state_root.mkdir(mode=0o700)
        env = {**os.environ, "ASHNAZG_STATE_ROOT": str(state_root),
               "ASHNAZG_TOKEN": harness.token, "ASHNAZG_AGENT_ADDR": harness.agent_addr}
        start = _run_live_session_command(
            [binary, "session", "start", "--worktree", str(root.resolve()),
             "--owner-id", owner_id, "--backend", "adb", "--mode", "fresh",
             "--client-kind", "cli", "--owner-pid", str(os.getpid()),
             "--action-scope", "fixture", "--allow-package", package,
             "--allow-operation", "tap", "--proof-out", str(proof_file)],
            env, label="lease start")
        try:
            lease = json.loads(start)
        except json.JSONDecodeError as exc:
            raise IntegrationFailure("live Android lease start returned malformed JSON") from exc
        if (not isinstance(lease, dict) or not isinstance(lease.get("session_id"), str)
                or not lease["session_id"] or type(lease.get("generation")) is not int
                or lease["generation"] <= 0 or lease.get("owner_id") != owner_id
                or not proof_file.is_file()):
            raise IntegrationFailure("live Android lease start returned an invalid lease")
        fence = ["--session-id", lease["session_id"], "--generation", str(lease["generation"]),
                 "--owner-id", owner_id, "--proof-file", str(proof_file)]
        try:
            output = _run_live_session_command(
                [sys.executable, "-B", "-m", "scripts.explore_android",
                 str(root / "examples/exploration/android.json"), "--live", "--budget", "2",
                 "--ashnazg", binary, *fence], env, label="exploration", timeout=120)
        finally:
            for action in ("drain", "release"):
                _run_live_session_command([binary, "session", action, *fence], env, label=f"lease {action}")

    try:
        report = json.loads(output)
    except json.JSONDecodeError as exc:
        raise IntegrationFailure("live Android exploration returned malformed JSON") from exc
    if (not isinstance(report, dict) or report.get("execution_kind") != "live_android_exploration"
            or report.get("status") != "observed" or report.get("live_backend") is not True
            or report.get("moves") != 2 or report.get("path") != ["Home", "Details", "Empty"]):
        raise IntegrationFailure("live Android exploration did not observe the expected two-tap journey")
    if not any(item.get("screen") == "Home" and item.get("action") == "tap:safe"
               for item in report.get("frontier", []) if isinstance(item, dict)):
        raise IntegrationFailure("live Android exploration lost the untried Home/tap:safe action")
    find_node(client.call("ui_snapshot"), test_id=f"{package}:id/explore_empty")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "live-exploration.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def verify_live_notes(client: RpcClient, harness: DeviceHarness, artifact_dir: Path) -> dict:
    """Check saved data, lost connections, process death, detours and routes on the notes fixture."""
    from scripts import android_notes  # it imports this module
    try:
        report = android_notes.verify(harness, client, artifact_dir)
    except RuntimeError as exc:
        raise IntegrationFailure(f"live notes checks stopped: {exc}") from exc
    if report["status"] != "passed":
        raise IntegrationFailure(f"live notes checks gave an unexpected result: {', '.join(report['mismatches'])}")
    return {"status": report["status"], "seconds": {name: check["seconds"] for name, check in report["checks"].items()},
            "cases": {name: {case["case"]: case["decision"]["outcome"] for case in check["cases"]}
                      for name, check in report["checks"].items()}}


def verify_change_during_snapshot(client: RpcClient, harness: DeviceHarness, rounds: int = 5) -> dict[str, int]:
    """A message shown for 1.5 s while a wait takes its snapshot must be seen, by expect and by ui_wait.

    A wait that misses it reports that it was never visible. Most rounds must succeed, not all:
    Android can hold back accessibility events for about five seconds after an app starts.
    """
    harness.launch_fixture("dev.ashnazg.fixture", ".WaitActivity")
    seen = {"expect": 0, "ui_wait": 0}
    for number in range(1, 2 * rounds + 1):
        condition = {"text": f"Message {number}"}
        if number <= rounds:
            result = client.call("ui_act", {"action": "tap", "target": {"text": "Show during expect"},
                                            "expect": {"visible": condition, "timeoutMs": 3000}})
            seen["expect"] += result["postcondition"]["matched"]
        else:
            client.call("ui_act", {"action": "tap", "target": {"text": "Show during wait"}})
            time.sleep(1.2)  # the screen arms itself one second after the tap
            result = client.call("ui_wait", {"condition": "visible", "target": condition, "timeoutMs": 3000})
            seen["ui_wait"] += result["matched"]
    if min(seen.values()) * 2 <= rounds:
        raise IntegrationFailure(f"waits missed a message shown during their snapshot: saw {seen} of {rounds} each")
    return seen


def verify_native_audit(harness: DeviceHarness, root: Path, artifact_dir: Path) -> dict:
    """Run Android's own accessibility audit and require exactly the two labels missing on purpose."""
    from scripts import native_audit
    apk = root / "agent-android/fixture/build/outputs/apk/androidTest/debug/fixture-debug-androidTest.apk"
    if not apk.is_file():
        raise IntegrationFailure(f"accessibility audit test APK is missing: {apk}")
    request = json.loads((root / "examples/accessibility/native-audit-live.json").read_text())
    request["platforms"] = ["android"]
    package = "dev.ashnazg.fixture.test"
    harness.adb_cmd("install", "-r", str(apk), timeout=180)
    try:
        report = native_audit.run(request, native_audit.InstrumentationAuditAdapter(
            serial=harness.serial, component=f"{package}/androidx.test.runner.AndroidJUnitRunner",
            test_class="dev.ashnazg.fixture.AccessibilityAuditTest", adb=harness.adb), live=True)
    finally:
        harness.adb_cmd("uninstall", package, check=False)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "native-audit-android.json").write_text(json.dumps(report, indent=2) + "\n")
    found = sorted((item["screen"], item["state"], item["rule"], item["target"]) for item in report["findings"])
    if report["uncovered"] or found != [
            ("notes", "missing_label", "SpeakableTextPresentCheck", "audit_notes_save"),
            ("queue", "missing_label", "SpeakableTextPresentCheck", "audit_queue_retry")]:
        raise IntegrationFailure("the accessibility audit did not find exactly the two missing labels: "
                                 f"{report['platforms'][0]['status']}, {report['platforms'][0]['reason']}, {found}")
    cleanup = report["platforms"][0]["cleanup"]
    if cleanup != "verified":
        raise IntegrationFailure("the accessibility audit did not prove that both of its apps ended")
    return {"outcome": report["outcome"], "coverage": report["coverage"], "issues": report["issues"], "cleanup": cleanup}


def source_metadata(root: Path) -> dict:
    try:
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout.strip()
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout
        return {"head": head, "dirty": bool(status), "github_sha": os.environ.get("GITHUB_SHA")}
    except (OSError, subprocess.SubprocessError):
        return {"head": None, "dirty": None, "github_sha": os.environ.get("GITHUB_SHA")}


def relative_artifact_paths(paths: list[Path]) -> list[str]:
    output = []
    for path in paths:
        try:
            output.append(str(path.resolve().relative_to(Path.cwd().resolve())))
        except ValueError:
            output.append(path.name)
    return sorted(output)


def artifact_evidence(run_dir: Path) -> tuple[list[str], list[str]]:
    screenshots = relative_artifact_paths(list(run_dir.glob("*.png")) + list(run_dir.glob("*.webp")))
    diagnostics = relative_artifact_paths(list(run_dir.glob("*.json")))
    return screenshots, diagnostics


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--readiness-timeout", type=float, default=45.0)
    parser.add_argument("--no-mcp", action="store_true", help="skip host MCP smoke (RPC checks still run)")
    parser.add_argument("--framework-fixtures", action="store_true",
                        help="also run the live notes checks and the Compose and React Native fixtures, "
                             "plus live exploration with MCP enabled")
    parser.add_argument("--native-audit", action="store_true",
                        help="also run the Android accessibility audit test, which is built separately")
    parser.add_argument("--bundle-fixture", nargs=2, action="append", default=[], metavar=("NAME", "SHA256"),
                        help="also run a pinned standalone hermes or expo fixture after the framework checks")
    parser.add_argument("--preinstalled-agent", action="store_true",
                        help="verify system agent and fixture APK bytes, then skip their installation")
    parser.add_argument("--output", type=Path, help="write the machine-readable acceptance summary")
    parser.add_argument("--artifacts", type=Path, default=Path("artifacts/integration"),
                        help="directory for screenshot evidence")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.bundle_fixture and not args.framework_fixtures:
        parser.error("--bundle-fixture requires --framework-fixtures")
    if args.native_audit and not args.framework_fixtures:
        parser.error("--native-audit requires --framework-fixtures")
    if len({name for name, _ in args.bundle_fixture}) != len(args.bundle_fixture):
        parser.error("duplicate standalone fixture")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + f"-{os.getpid()}"
    artifact_dir = args.artifacts / run_id
    harness = None
    client = None
    failure_snapshot = None
    failure_logs: list[dict] = []
    live_exploration = live_notes = audited = None
    try:
        binary = os.environ.get("ASHNAZG_BIN") or str(args.root / "target/debug/ashnazg")
        if not args.no_mcp and not Path(binary).is_file():
            raise HarnessError(f"host binary not found: {binary}; build it or set ASHNAZG_BIN")
        bundles = {name: bundled_preflight(binary, args.root, name, digest)
                   for name, digest in args.bundle_fixture}
        harness = DeviceHarness(args.readiness_timeout)
        agent, fixture = artifact_apks(args.root)
        preinstalled_hashes = verify_preinstalled_apks(harness, agent, fixture) if args.preinstalled_agent else None
        harness.wait_for_stable_configuration()
        harness.start(agent, fixture, install=not args.preinstalled_agent)
        client = RpcClient(harness.token)
        try:
            prepare_native_fixture(client, harness)
            rpc_passed = verify_rpc(client, artifact_dir)
            if args.framework_fixtures and not args.no_mcp:
                live_exploration = verify_live_android_exploration(
                    binary, harness, args.root, artifact_dir, client=client)
                rpc_passed.append("live_android_exploration")
            if args.framework_fixtures:
                live_notes = verify_live_notes(client, harness, artifact_dir)
                rpc_passed.append("live_notes_outcomes")
                verify_change_during_snapshot(client, harness)
                rpc_passed.append("wait_sees_change_during_snapshot")
                if args.native_audit:
                    audited = verify_native_audit(harness, args.root, artifact_dir)
                    rpc_passed.append("native_accessibility_audit")
                compose_apk = args.root / "fixtures/compose/build/outputs/apk/debug/compose-debug.apk"
                rn_apk = args.root / "fixtures/reactnative/build/outputs/apk/debug/reactnative-debug.apk"
                harness.install(compose_apk, rn_apk)
                rpc_passed.extend(verify_framework_fixture(
                    client, harness, "com.ashnazg.fixture.compose", "com.ashnazg.fixture.compose.MainActivity",
                    "compose-button", "Compose count: 0", "Compose count: 1", artifact_dir))
                rpc_passed.extend(verify_compose_late_changes(client))
                rpc_passed.extend(verify_compose_in_native_screen(client, harness))
                rpc_passed.extend(verify_taps_at_the_edge(client, harness))
                rpc_passed.extend(verify_framework_fixture(
                    client, harness, "com.ashnazg.fixture.reactnative", "com.ashnazg.fixture.reactnative.MainActivity",
                    "rn-button", "React Native count: 0", "React Native count: 1", artifact_dir))
                for name in ("hermes", "expo"):
                    if name not in bundles:
                        continue
                    apk, proof = bundles[name]
                    if hashlib.sha256(apk.read_bytes()).hexdigest() != proof["sha256"]:
                        raise IntegrationFailure("standalone APK changed after preflight")
                    harness.adb_cmd("install", "-r", str(apk), timeout=180)
                    app = proof["package"]
                    installed = harness.adb_cmd("shell", "pm", "path", app)
                    paths = [s.removeprefix("package:") for s in installed.stdout.splitlines()
                             if s.startswith("package:/data/app/")]
                    if len(paths) != 1 or not paths[0].endswith("/base.apk"):
                        raise IntegrationFailure("standalone fixture did not install as a single package")
                    with tempfile.TemporaryDirectory() as tmp:
                        copied = Path(tmp) / "installed.apk"
                        harness.adb_cmd("pull", paths[0], str(copied), timeout=120)
                        if hashlib.sha256(copied.read_bytes()).hexdigest() != proof["sha256"]:
                            raise IntegrationFailure("standalone fixture installed hash differs from approved build")
                    label = name.capitalize()
                    activity = "com.ashnazg.fixture.reactnative.MainActivity" if name == "hermes" else ".MainActivity"
                    rpc_passed.extend(verify_framework_fixture(
                        client, harness, app, activity, "engine-button", f"{label} count: 0",
                        f"{label} count: 1", artifact_dir, bundle=proof))
                    rpc_passed.append(f"{name}_installed_digest_and_live_js_sentinel")
        finally:
            client.close()
            failure_snapshot = client.last_snapshot
            failure_logs = client.last_logs
            client = None
        mcp_passed = [] if args.no_mcp else verify_http_auth(binary, harness) + verify_mcp(
            binary, harness, artifact_dir, fixture.resolve())
        if not args.no_mcp and args.framework_fixtures:
            mcp_passed.extend(verify_mcp(binary, harness, artifact_dir, fixture.resolve(), extensions=True))
        screenshots, diagnostics = artifact_evidence(artifact_dir)
        summary = {"device": harness.serial, "cold_setup_ms": round(harness.cold_setup_ms, 3),
                   "rpc_checks": rpc_passed, "mcp_checks": mcp_passed,
                   "run_mode": {"mcp": not args.no_mcp, "framework_fixtures": args.framework_fixtures},
                   "preinstalled_agent": args.preinstalled_agent,
                   "preinstalled_apk_sha256": preinstalled_hashes,
                   "framework_fixtures": args.framework_fixtures,
                   "run_id": run_id, "source": source_metadata(args.root),
                   "screenshot_evidence": screenshots, "diagnostic_evidence": diagnostics}
        if live_exploration is not None:
            summary["live_exploration"] = live_exploration
        if live_notes is not None:
            summary["live_notes"] = live_notes
        if audited is not None:
            summary["native_audit"] = audited
        if bundles:
            summary["bundle_fixtures"] = {name: proof for name, (_, proof) in bundles.items()}
        rendered = json.dumps(summary, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered + "\n")
        print(rendered)
        return 0
    except (HarnessError, IntegrationFailure, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        if client is not None:
            failure_snapshot = client.last_snapshot
            failure_logs = client.last_logs
        diagnostic_collection_error = None
        if harness is not None:
            try:
                harness.collect_failure_diagnostics(artifact_dir)
            except Exception as diagnostic_exc:
                # Do not let optional diagnostics replace the original acceptance failure.
                message = str(diagnostic_exc).replace(harness.token, "<redacted>") if harness.token else str(diagnostic_exc)
                diagnostic_collection_error = f"{type(diagnostic_exc).__name__}: {message[:300]}"
        if failure_snapshot is not None:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / "failure-snapshot.json").write_text(json.dumps(safe_snapshot(failure_snapshot), indent=2) + "\n")
        if failure_logs:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / "failure-logs.json").write_text(json.dumps(failure_logs, indent=2) + "\n")
        summary = {"run_id": run_id, "run_mode": {"mcp": not args.no_mcp,
                                                     "framework_fixtures": args.framework_fixtures},
                   "framework_fixtures": args.framework_fixtures,
                   "source": source_metadata(args.root), "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                   "diagnostic_evidence": relative_artifact_paths(list(artifact_dir.glob("*.json")))}
        if diagnostic_collection_error:
            summary["diagnostic_collection_error"] = diagnostic_collection_error
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(summary, indent=2) + "\n")
        print(f"integration failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
        if harness is not None:
            harness.cleanup()


if __name__ == "__main__":
    # `android_notes` imports this file by name. Run that copy, so both sides share one set of classes.
    from scripts import integration
    raise SystemExit(integration.main())
