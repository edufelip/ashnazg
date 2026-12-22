# Ashnazg Experience Improvements Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` or `superpowers:executing-plans` to implement this plan task-by-task.

**Goal:** Add a local, deterministic experience layer for worker coordination, human handoff, trusted app readiness, bounded evidence, replay, branching, comparison, exploration, and failure reduction.

**Architecture:** The experience layer consumes the shared flow resolver and the session lease without owning either one. It uses small pure Python modules for schemas, mock replay, graph construction, redaction, comparison, and minimization, with the existing simulator and guest-control adapters behind narrow interfaces. Real device actions remain explicit and owned by the session and controls plans, while all regression and minimization paths run against disposable local mocks.

**Tech Stack:** Python 3.11+ standard library, existing `research/x86sim/journey.py` semantics, existing Rust CLI session boundary, JSON Lines receipts, local HTML, and the repository's `unittest` test suite. No new network service, credential store, LLM, or runtime dependency is introduced.

[Program](../2026-12-21-ashnazg.md) · [Integration order](backlog.md)

## Files and scope

Create the following focused modules and tests.

- Create `scripts/experience/__init__.py` with the package version and no side effects.
- Create `scripts/experience/contracts.py` for shared identity, assertion, frame, handoff, and diagnostic path validation.
- Create `scripts/experience/grid.py` for the local read-only worker grid.
- Create `scripts/experience/handoff.py` for explicit human input pauses and acknowledgements.
- Create `scripts/experience/readiness.py` for trusted app and ready-screen verification consumed by the launch owner.
- Create `scripts/experience/flight_recorder.py` for bounded redacted records and failure bundles.
- Create `scripts/experience/replay.py` for deterministic flow replay and Maestro export.
- Create `scripts/experience/checkpoints.py` for seeded mock-state checkpoints and branch manifests.
- Create `scripts/experience/divergence.py` for synchronized base and branch comparison output.
- Create `scripts/experience/matrix.py` for locale, font, theme, and viewport expansion.
- Create `scripts/experience/viewer_pacing.py` for an independent read-only frame sampler.
- Create `scripts/experience/scenarios.py` and `scripts/experience/http_replay.py` for seeded parallel mock scenarios and deterministic HTTP replay.
- Create `scripts/experience/screen_graph.py` for observed screen graphs and unexplored visible actions.
- Create `scripts/experience/minimize.py` for bounded delta debugging on disposable mock inputs.
- Create `scripts/experience/platform_compare.py` for accessibility, behavior, and visual comparison.
- Create `tests/test_experience_contracts.py`, `tests/test_experience_grid.py`, `tests/test_experience_handoff.py`, `tests/test_experience_readiness.py`, `tests/test_experience_flight_recorder.py`, `tests/test_experience_replay.py`, `tests/test_experience_checkpoints.py`, `tests/test_experience_divergence.py`, `tests/test_experience_matrix.py`, `tests/test_experience_viewer_pacing.py`, `tests/test_experience_scenarios.py`, `tests/test_experience_screen_graph.py`, `tests/test_experience_minimize.py`, and `tests/test_experience_platform_compare.py`.
- Create `tests/fixtures/experience/` with only synthetic trees, frame bytes, mock HTTP JSONL, seeded state, and flow examples.
- Create `tests/fixtures/experience/support.py` with test-only fake guests, frame sources, clocks, state builders, and assertion records used by the focused tests.
- Create `docs/experience.md` with the user-facing commands, artifact contract, and limitations after the implementation is accepted.
- The sessions plan owns the global lease and CLI launch wiring. The controls plan owns guest actions and screenshot crop. The evidence plan owns verdicts and JUnit. The iOS plan owns `scripts/flow_spec.py`, `docs/flows.md`, and platform target resolution. This plan consumes those interfaces and must not duplicate them.

The shared flow input is the following schema 1 object.

```json
{
  "schema": 1,
  "case_id": "guest.home",
  "requires": ["ui.tree", "ui.tap"],
  "steps": [
    {"id": "enter", "op": "tap", "target": {"testId": "login-guest-cta"}},
    {"id": "ready", "op": "assert_visible", "target": {"testId": "home-feed"}, "timeout_ms": 5000,
     "platforms": {"ios": {"target": {"testId": "home-location-place"}}}}
  ]
}
```

Every joined experience receipt uses the shared identity fields `run_id`, `manifest_sha256`, `case_id`, `replica`, `attempt`, `worker_id`, `session_id`, `generation`, `backend`, `mode`, and `status`. `replica` is zero based. `attempt` is one based. `assertions` is an array of `{id, status}` objects using `passed` or `failed` for definitive outcomes. `diagnostics` contains relative paths only. A missing observation is `inconclusive` or `blocked`, never a passing default.

The test support module exposes only deterministic helpers. Define `fixture_predicate` so only a seeded trace ending at the original failing assertion matches, and `fixture_transport` so each scenario gets a fresh copy of the mock exchange list. `FakeGuest` implements `tap(test_id)`, `visible(test_id)`, and `platform`. `FakeFrameSource` returns the next frame from a fixed `(sequence, timestamp)` list. `FakeClock` implements `now()` and `sleep(seconds)`. `make_seed(path)`, `record(run_id, case_id, replica, step_id, frame_id, status)`, `make_android_run()`, and `make_ios_run_without_tree()` build synthetic data under a temporary directory. None of these helpers can open a process or socket.

<a id="i49"></a>
<a id="i50"></a>
### Task 1  Read-only worker grid and explicit human handoff

**Files:**
- Create `scripts/experience/contracts.py`
- Create `scripts/experience/grid.py`
- Create `scripts/experience/handoff.py`
- Create `tests/test_experience_contracts.py`
- Create `tests/test_experience_grid.py`
- Create `tests/test_experience_handoff.py`
- Create `tests/fixtures/experience/worker-grid.json`

- [ ] **Step 1  Write failing contract and grid tests**

```python
import unittest

from scripts.experience.contracts import validate_record
from scripts.experience.grid import render_grid

class GridTests(unittest.TestCase):
    def test_grid_is_sorted_and_contains_only_read_only_fields(self):
        rows = [
            {"worker_id": "w2", "owner_id": "o", "branch": "b", "step_id": "ready", "frame_id": "f2", "status": "waiting"},
            {"worker_id": "w1", "owner_id": "o", "branch": "a", "step_id": "enter", "frame_id": "f1", "status": "running"},
        ]
        result = render_grid(rows)
        self.assertEqual([row["worker_id"] for row in result["workers"]], ["w1", "w2"])
        self.assertEqual(set(result["workers"][0]), {"worker_id", "owner_id", "branch", "step_id", "frame_id", "status"})
        self.assertTrue(result["read_only"])
        self.assertIn("<table", result["html"])

    def test_record_rejects_absolute_diagnostic_paths(self):
        record = {"run_id": "r1", "manifest_sha256": "a" * 64, "case_id": "c", "replica": 0, "attempt": 1,
                  "worker_id": "w1", "session_id": "opaque", "generation": 1,
                  "backend": "mock", "mode": "replay", "status": "passed",
                  "assertions": [], "diagnostics": ["/tmp/secret.log"]}
        with self.assertRaisesRegex(ValueError, "relative"):
            validate_record(record)
```

- [ ] **Step 2  Run the focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_*.py' -v`.

Expected result is an import failure because the experience package does not exist yet.

- [ ] **Step 3  Implement the minimal read-only contracts**

```python
import html
import json
from pathlib import Path

REQUIRED_IDENTITY = ("run_id", "manifest_sha256", "case_id", "replica", "attempt", "worker_id",
                     "session_id", "generation", "backend", "mode", "status")

def write_json_atomic(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, sort_keys=True) + "\n")
    temporary.replace(path)

def read_json(path):
    return json.loads(Path(path).read_text())

def validate_record(record):
    missing = [name for name in REQUIRED_IDENTITY if name not in record]
    if missing:
        raise ValueError(f"missing record fields: {','.join(missing)}")
    if type(record["replica"]) is not int or record["replica"] < 0:
        raise ValueError("replica must be a zero-based integer")
    if type(record["attempt"]) is not int or record["attempt"] < 1:
        raise ValueError("attempt must be a one-based integer")
    if type(record["generation"]) is not int or record["generation"] < 1:
        raise ValueError("generation must be a positive integer")
    for path in record.get("diagnostics", []):
        if not isinstance(path, str) or not path or path.startswith("/") or ".." in Path(path).parts:
            raise ValueError("diagnostics must contain relative paths")
    return record

def render_grid(rows):
    allowed = ("worker_id", "owner_id", "branch", "step_id", "frame_id", "status")
    workers = [{key: row.get(key) for key in allowed} for row in rows]
    workers.sort(key=lambda row: (row["worker_id"], row["branch"], row["step_id"]))
    cells = "".join("<tr>" + "".join(f"<td>{html.escape(str(row[key] or ''))}</td>" for key in allowed) + "</tr>"
                    for row in workers)
    return {"schema": 1, "read_only": True, "workers": workers,
            "html": "<table><tbody>" + cells + "</tbody></table>"}
```

The grid reads a lease snapshot supplied by the sessions owner and never writes a session, sends a guest action, or changes a branch. It shows `owner_id`, `branch`, `step_id`, and `frame_id` exactly as observed. It marks a stale generation as `stale` instead of silently adopting it.

- [ ] **Step 4  Add the explicit handoff state machine**

```python
def request_handoff(path, *, handoff_id, reason, expected_input, expires_at):
    if not reason or not expected_input or expires_at <= 0:
        raise ValueError("handoff requires a reason, expected input, and positive expiry")
    write_json_atomic(path, {"schema": 1, "id": handoff_id, "status": "waiting",
                             "reason": reason, "expected_input": expected_input,
                             "expires_at": expires_at})

def acknowledge(path, handoff_id, response, now):
    item = read_json(path)
    if item.get("id") != handoff_id or item.get("status") != "waiting":
        raise ValueError("handoff is not awaiting this acknowledgement")
    if now >= item["expires_at"]:
        raise TimeoutError("handoff expired")
    if not isinstance(response, str) or not response.strip():
        raise ValueError("human response is required")
    item.update(status="acknowledged", response=response.strip())
    write_json_atomic(path, item)
    return item
```

The worker stops before the action that needs a person. It prints the handoff ID, reason, expected input, expiry, and a local acknowledgement command. It never asks for a password, token, one-time code, or raw credential in an artifact. Duplicate acknowledgements, expired acknowledgements, and acknowledgements from another handoff ID fail closed.

- [ ] **Step 5  Run focused tests and failure cases**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_*.py' -v`.

Expected result is all focused tests passing, including stale-generation, duplicate-acknowledgement, expiry, absolute-path, and traversal rejection cases. A failed atomic write must leave the previous snapshot intact.

- [ ] **Step 6  Commit the isolated contract and handoff slice**

```bash
git add scripts/experience tests/test_experience_contracts.py tests/test_experience_grid.py tests/test_experience_handoff.py tests/fixtures/experience/worker-grid.json
git commit -m "feat(experience): add read-only worker grid and human handoff"
```

Rollback by selecting the task's `feat(experience): add read-only worker grid and human handoff` commit from `git log --oneline`, reverting that exact SHA with the normal Git revert operation, and rerunning the focused unittest modules. Do not delete session state or guest artifacts during rollback.

<a id="i51"></a>
### Task 2  Trusted app open and verified readiness

**Files:**
- Create `scripts/experience/readiness.py`
- Create `tests/test_experience_readiness.py`
- Create `tests/fixtures/experience/trusted-app/Info.plist`
- Create `tests/fixtures/experience/readiness-tree.json`
- Read `src/linux_sim.rs` and the launch contract produced by the sessions plan

The sessions plan owns the `ashnazg run --execute PATH` command and lease acquisition. This task defines the verifier that command invokes after its owned session reaches backend readiness and before it reports the app as ready. It must not add a second launcher or bypass the session owner.

- [ ] **Step 1  Write failing readiness tests**

```python
import plistlib
import tempfile
import unittest
from pathlib import Path

from scripts.experience.readiness import verify_app_and_ready

def make_fixture_app(tmp_path):
    app = tmp_path / "Fixture.app"
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.example.fixture"})
    )
    return app

class ReadinessTests(unittest.TestCase):
    def test_ready_requires_trusted_bundle_and_flow_target(self):
        with tempfile.TemporaryDirectory() as directory:
            app = make_fixture_app(Path(directory))
            tree = {"schema": 1, "nodes": [{"testId": "home-feed", "visible": True, "enabled": True}]}
            result = verify_app_and_ready(app, expected_bundle="com.example.fixture", tree=tree,
                                          ready_target={"testId": "home-feed"})
            self.assertEqual(result["bundle_id"], "com.example.fixture")
            self.assertTrue(result["ready"])

    def test_ready_refuses_missing_or_ambiguous_target(self):
        with tempfile.TemporaryDirectory() as directory:
            app = make_fixture_app(Path(directory))
            tree = {"schema": 1, "nodes": [{"testId": "home-feed", "visible": True},
                                             {"testId": "home-feed", "visible": True}]}
            with self.assertRaisesRegex(ValueError, "exactly one"):
                verify_app_and_ready(app, expected_bundle="com.example.fixture", tree=tree,
                                     ready_target={"testId": "home-feed"})
```

- [ ] **Step 2  Run the focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_readiness.py' -v`.

Expected result is an import failure before the verifier exists.

- [ ] **Step 3  Implement trust and readiness checks**

```python
import hashlib
import plistlib

def verify_app_and_ready(app, *, expected_bundle, tree, ready_target):
    info = app / "Info.plist"
    if app.is_symlink() or info.is_symlink() or not info.is_file():
        raise ValueError("trusted app bundle is missing a regular Info.plist")
    data = info.read_bytes()
    bundle_id = plistlib.loads(data).get("CFBundleIdentifier")
    plist_sha256 = hashlib.sha256(data).hexdigest()
    if bundle_id != expected_bundle:
        raise ValueError("app bundle identifier does not match the flow")
    nodes = [node for node in tree.get("nodes", [])
             if node.get("testId") == ready_target.get("testId")
             and node.get("visible") is True and node.get("enabled", True) is True]
    if len(nodes) != 1:
        raise ValueError("ready target must match exactly one visible enabled node")
    return {"bundle_id": bundle_id, "ready": True, "target": ready_target["testId"],
            "plist_sha256": plist_sha256}
```

The launch owner passes the exact resolved flow target and the backend's observed tree. Readiness fails for an untrusted path, bundle mismatch, missing tree, ambiguous target, failed app launch, or a session generation mismatch. It never retries an app action and never reports readiness from a banner alone. The existing Linux simulator startup log remains evidence for simulator boot, while this verifier is evidence for the requested app screen.

- [ ] **Step 4  Exercise the public launch boundary with a fake backend**

The plist check is a synthetic iOS readiness example. I02 pins the trusted app tree and verifies the executing app identity. For Android use the I33 package and digest, I37 bundle and exact foreground package, with the same unique selector requirement. `manifest_sha256` always comes from the frozen workload. Hashes of an individual plist or APK are separate fields.

Add a launch-owner integration fixture in `tests/test_experience_readiness.py` that starts a temporary backend script, emits the existing `iOS simulator is up` marker, returns the synthetic tree, and invokes the sessions plan's `ashnazg run --execute PATH` entry point. Assert one command produces a `ready` receipt with the shared identity fields, `manifest_sha256`, and a relative diagnostic path. Assert app exit nonzero, missing marker, and stale generation return nonzero without dispatching the flow.

Run `python3 -B -m unittest discover -s tests -p 'test_experience_readiness.py' -v`.

Expected result is PASS for one-command readiness and explicit failures for app launch failure, timeout, stale lease generation, missing target, and ambiguous target. No test starts Darling, x86Sim, ADB, or a real app.

- [ ] **Step 5  Commit the verifier contract**

```bash
git add scripts/experience/readiness.py tests/test_experience_readiness.py tests/fixtures/experience/trusted-app tests/fixtures/experience/readiness-tree.json
git commit -m "feat(experience): verify trusted app readiness"
```

Rollback removes the verifier and test fixtures only. Keep the sessions launch changes separate so a rollback cannot orphan a live session.

<a id="i52"></a>
### Task 3  Bounded redacted flight recorder and failure bundle

**Files:**
- Modify `scripts/experience/contracts.py`
- Create `scripts/experience/flight_recorder.py`
- Create `tests/test_experience_flight_recorder.py`
- Create `tests/fixtures/experience/secret-input.jsonl`

- [ ] **Step 1  Write failing redaction and budget tests**

```python
import tempfile
import unittest
from pathlib import Path

from scripts.experience.flight_recorder import FlightRecorder

class RecorderTests(unittest.TestCase):
    def test_recorder_redacts_secrets_and_keeps_relative_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory, max_events=3, max_bytes=512)
            recorder.event("action", {"id": "enter", "op": "tap",
                                       "target": {"testId": "login-guest-cta"}})
            recorder.event("network", {"host": "api.test", "path": "/items",
                                        "status": 200, "duration_ms": 12})
            recorder.event("log", {"message": "Authorization: Bearer secret"})
            recorder.attach("logs/failure.log", b"secret\nvisible\n")
            recorder.finish(identity={"run_id": "r1", "case_id": "guest.home", "replica": 0,
                                      "attempt": 1, "worker_id": "w1", "session_id": "opaque",
                                      "generation": 1, "backend": "mock", "mode": "replay",
                                      "manifest_sha256": "a" * 64}, status="failed")
            raw = (Path(directory) / "events.jsonl").read_text()
            self.assertNotIn("secret", raw)
            self.assertIn("logs/failure.log", (Path(directory) / "receipt.json").read_text())
            self.assertNotIn(b"secret", (Path(directory) / "logs/failure.log").read_bytes())

    def test_recorder_refuses_unbounded_and_absolute_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = FlightRecorder(directory, max_events=1, max_bytes=16)
            with self.assertRaisesRegex(ValueError, "relative"):
                recorder.attach("/etc/passwd", b"x")
            with self.assertRaisesRegex(ValueError, "budget"):
                recorder.event("log", {"message": "x" * 1000})
```

- [ ] **Step 2  Run the focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_flight_recorder.py' -v`.

Expected result is an import failure before the recorder exists.

- [ ] **Step 3  Implement bounded redaction and atomic output**

```python
import re
import json
from pathlib import Path
from scripts.experience.contracts import validate_record, write_json_atomic

SECRET_KEYS = {"authorization", "cookie", "set-cookie", "token", "password", "secret"}

def redact(value):
    if isinstance(value, dict):
        return {key: "<redacted>" if key.casefold() in SECRET_KEYS else redact(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return re.sub(r"(?i)(token|password|secret)=([^&\s]+)", r"\1=<redacted>", value)
    return value

class FlightRecorder:
    def __init__(self, root, *, max_events=2048, max_bytes=8 * 1024 * 1024):
        self.root, self.max_events, self.max_bytes = Path(root), max_events, max_bytes
        self.events, self.used = [], 0
        self.assertions, self.diagnostics = [], []

    def event(self, kind, payload):
        if kind == "log":
            payload = {"message": "<redacted>"}
        elif kind == "network":
            payload = {k: payload[k] for k in ("status", "duration_ms") if k in payload}
        elif kind == "action":
            payload = {k: payload[k] for k in ("id", "op") if k in payload}
        else:
            raise ValueError("unsupported event kind")
        item = {"index": len(self.events), "kind": kind, "payload": redact(payload)}
        encoded = (json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n").encode()
        if len(self.events) >= self.max_events or self.used + len(encoded) > self.max_bytes:
            raise ValueError("flight recorder budget exceeded")
        self.events.append(item)
        self.used += len(encoded)

    def attach(self, name, raw):
        if name != "logs/failure.log" or name in self.diagnostics:
            raise ValueError("invalid or duplicate relative attachment")
        summary = f"log content withheld ({len(raw)} bytes)\n".encode()
        if self.used + len(summary) > self.max_bytes:
            raise ValueError("flight recorder budget exceeded")
        write_private_bytes(self.root, name, summary)
        self.diagnostics.append(name)
        self.used += len(summary)

    def finish(self, *, identity, status):
        if not re.fullmatch(r"[0-9a-f]{64}", identity.get("manifest_sha256", "")):
            raise ValueError("joined receipt requires manifest_sha256")
        validate_record({**identity, "status": status, "assertions": self.assertions,
                         "diagnostics": sorted(self.diagnostics)})
        records = b"".join((json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n").encode()
                           for e in self.events)
        write_private_bytes(self.root, "events.jsonl", records)
        write_json_atomic(self.root / "receipt.json", redact({"schema": 1, **identity,
                                                               "status": status,
                                                               "assertions": self.assertions,
                                                               "diagnostics": sorted(self.diagnostics)}))
```

Use I04 for `write_private_bytes` and atomic JSON writes. Resolve descendants under a held private directory, reject symlinks and unexpected existing entries, and flush before publication. Limit input lengths before decoding, validate event IDs against the manifest, and positive-list individual fields per event type. A raw attachment should default to a withheld summary. The starting example emits only opaque log metadata. Add sanitized log categories and approved frame handling with canary tests before retaining any content. Keep synthetic `mock/replay` examples in the test harness. They are never I65 engines or qualifying modes.

The recorder stores bounded action metadata, sanitized logs, frame hashes and redacted network summaries. It does not retain request bodies, auth headers, cookies, raw URLs with query strings, environment dumps, or unbounded stderr. A frame attachment is copied beneath the run root after rejecting symlinks and traversal. The failure bundle contains `manifest.json`, `events.jsonl`, and only listed relative diagnostics. Its manifest carries the shared identity and a failure code without verdict or JUnit fields.

- [ ] **Step 4  Add failure bundle tests**

Cover event and byte limits, duplicate attachment names, symlink rejection, atomic replacement, malformed JSON, redaction of nested fields, redaction of query strings, and truncation metadata. A budget failure must preserve prior complete records and write `status: "failed_to_record"` rather than pretending evidence is complete.

Run `python3 -B -m unittest discover -s tests -p 'test_experience_flight_recorder.py' -v`.

Expected result is PASS with no secret substring in JSONL, manifest, or copied diagnostics. An absent frame or log is listed as missing and never counted as zero.

- [ ] **Step 5  Commit the recorder**

```bash
git add scripts/experience/contracts.py scripts/experience/flight_recorder.py tests/test_experience_flight_recorder.py tests/fixtures/experience/secret-input.jsonl
git commit -m "feat(experience): add bounded redacted flight recorder"
```

Rollback removes only recorder output code. Existing evidence remains untouched because the recorder writes to a new run directory.

<a id="i54"></a>
### Task 4  Deterministic regression flow and Maestro export

**Files:**
- Create `scripts/experience/replay.py`
- Create `tests/test_experience_replay.py`
- Create `tests/fixtures/experience/guest-home.json`
- Create `tests/fixtures/experience/maestro-guest-home.yaml`
- Read `scripts/flow_spec.py` and `docs/flows.md` from the iOS plan

- [ ] **Step 1  Write failing replay and export tests**

```python
import json
from pathlib import Path
import unittest

from tests.fixtures.experience.support import FakeGuest
from scripts.experience.replay import export_maestro, replay

class ReplayTests(unittest.TestCase):
    def test_replay_is_deterministic_and_uses_platform_target_override(self):
        flow = json.loads(Path("tests/fixtures/experience/guest-home.json").read_text())
        guest = FakeGuest({"login-guest-cta": True, "home-location-place": True})
        first = replay(flow, guest, seed=17)
        second = replay(flow, FakeGuest({"login-guest-cta": True, "home-location-place": True}), seed=17)
        self.assertEqual(first["assertions"], second["assertions"])
        self.assertEqual(first["status"], "passed")
        self.assertIn('id: "login-guest-cta"', export_maestro(flow, platform="ios",
                                                              package_id="com.example.fixture"))

    def test_replay_rejects_credentials_and_unknown_operations(self):
        flow = {"schema": 1, "case_id": "bad", "requires": ["ui.tap"],
                "steps": [{"id": "bad", "op": "type", "value": "password=secret"}]}
        with self.assertRaisesRegex(ValueError, "credential"):
            replay(flow, FakeGuest({}), seed=1)
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_replay.py' -v`.

Expected result is an import failure before replay exists.

- [ ] **Step 3  Implement the resolved replay and deterministic exporter**

```python
import re

def contains_credential_literal(value):
    if isinstance(value, dict):
        return any(contains_credential_literal(key) or contains_credential_literal(item)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(contains_credential_literal(item) for item in value)
    return isinstance(value, str) and re.search(r"(?i)(password|token|secret|authorization)=?", value) is not None

def replay(flow, guest, *, seed):
    if contains_credential_literal(flow):
        raise ValueError("credential-like value is not allowed in a replay flow")
    resolved = resolve_flow(parse_flow(flow), platform=guest.platform)
    assertions, events = [], []
    if not any(step.op == "assert_visible" for step in resolved.steps):
        raise ValueError("replay flow must contain an assertion")
    for step in resolved.steps:
        if step.op == "tap":
            guest.tap(step.target["testId"])
        elif step.op == "assert_visible":
            status = "passed" if guest.visible(step.target["testId"]) else "failed"
            assertions.append({"id": step.id, "status": status})
        else:
            raise ValueError(f"unsupported replay operation {step.op}")
        events.append({"id": step.id, "op": step.op})
        if assertions and assertions[-1]["status"] == "failed":
            break
    status = "passed" if all(row["status"] == "passed" for row in assertions) else "failed"
    return {"schema": 1, "seed": seed, "status": status, "assertions": assertions, "events": events}

def export_maestro(flow, *, platform, package_id):
    if contains_credential_literal(flow):
        raise ValueError("credential-like value is not allowed in an export")
    resolved = resolve_flow(parse_flow(flow), platform=platform)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", package_id):
        raise ValueError("package_id is invalid")
    lines = [f'appId: "{package_id}"', "---"]
    for step in resolved.steps:
        if step.op == "tap":
            lines += ["- tapOn:", "    id: " + json.dumps(step.target["testId"])]
        elif step.op == "assert_visible":
            lines += ["- assertVisible:", "    id: " + json.dumps(step.target["testId"])]
        else:
            raise ValueError(f"cannot export operation {step.op}")
    return "\n".join(lines) + "\n"
```

`resolve_flow` is the iOS plan's parser and platform resolver. Replay dispatches only resolved operations supported by the selected mock adapter. It has no credential input, no network fallback, no LLM planning, no wall-clock sleeps, and no coordinate guessing. Maestro output uses stable test IDs and refuses unsupported or unresolved steps.

- [ ] **Step 4  Add deterministic failure and artifact tests**

Assert exact event order, stable output for the same seed, different output identity for different seeds, platform target overrides, unsupported operation rejection, missing capability rejection, and no secret or absolute path in exported YAML or replay JSON.

Run `python3 -B -m unittest discover -s tests -p 'test_experience_replay.py' -v`.

Expected result is PASS. A failed replay stops at the failed step and records the failed assertion without dispatching later steps.

- [ ] **Step 5  Commit replay and export**

```bash
git add scripts/experience/replay.py tests/test_experience_replay.py tests/fixtures/experience/guest-home.json tests/fixtures/experience/maestro-guest-home.yaml
git commit -m "feat(experience): add deterministic flow replay and export"
```

Rollback deletes the exporter and replay adapter. Keep flow definitions owned by the iOS plan unchanged.

<a id="i55"></a>
<a id="i76"></a>
### Task 5  Synchronized divergence viewer and safe seeded branches

**Files:**
- Create `scripts/experience/checkpoints.py`
- Create `scripts/experience/divergence.py`
- Create `tests/test_experience_checkpoints.py`
- Create `tests/test_experience_divergence.py`
- Create `tests/fixtures/experience/seed-state/`

- [ ] **Step 1  Write failing checkpoint and divergence tests**

```python
import tempfile
import unittest

from scripts.experience.checkpoints import branch_from_seed
from scripts.experience.divergence import build_report
from tests.fixtures.experience.support import make_seed, record

class BranchAndDivergenceTests(unittest.TestCase):
    def test_branch_is_private_deterministic_and_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = make_seed(root / "seed")
            left = branch_from_seed(seed, root / "left", branch="base", seed_value=7)
            right = branch_from_seed(seed, root / "right", branch="copy", seed_value=7)
            self.assertEqual(left["state_sha256"], right["state_sha256"])
            (root / "left/data.json").write_text('{"count":1}')
            self.assertEqual((root / "right/data.json").read_text(), '{"count":0}')

    def test_divergence_aligns_case_replica_step_and_frame(self):
        base = [record("r1", "guest.home", 0, "ready", "f1", "passed")]
        branch = [record("r2", "guest.home", 0, "ready", "f2", "failed")]
        report = build_report(base, branch)
        self.assertEqual(report["rows"][0]["key"], ["guest.home", 0, "ready"])
        self.assertEqual(report["rows"][0]["status"], {"base": "passed", "branch": "failed"})
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_checkpoints.py' -v && python3 -B -m unittest discover -s tests -p 'test_experience_divergence.py' -v`.

Expected result is an import failure before the modules exist.

- [ ] **Step 3  Implement safe checkpoint manifests**

```python
import hashlib
import json

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def digest_manifest(files):
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()

def branch_from_seed(seed_root, destination, *, branch, seed_value):
    seed_root = Path(seed_root).resolve(strict=True)
    destination = Path(destination).resolve()
    if destination.exists() or destination == seed_root or seed_root in destination.parents:
        raise ValueError("branch destination must be a fresh sibling")
    files = []
    for source in sorted(seed_root.rglob("*")):
        if source.is_symlink():
            raise ValueError("seed state cannot contain symlinks")
        if source.is_file():
            relative = source.relative_to(seed_root)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            files.append({"path": relative.as_posix(), "sha256": sha256(target)})
    manifest = {"schema": 1, "branch": branch, "seed": seed_value,
                "state_sha256": digest_manifest(files), "files": files}
    write_json_atomic(destination / "checkpoint.json", manifest)
    return manifest
```

Only synthetic mock state is branchable. The function rejects symlinks, absolute paths, path traversal, an existing destination, a live session directory, and a missing or modified parent manifest. Branch identity includes parent digest, seed, and branch name. It never copies credentials, simulator state, ADB data, or raw host paths.

- [ ] **Step 4  Implement the local synchronized viewer**

```python
def build_report(base, branch):
    def index(rows):
        return {(row["case_id"], row["replica"], row["step_id"]): row for row in rows}
    left, right = index(base), index(branch)
    rows = []
    for key in sorted(set(left) | set(right)):
        a, b = left.get(key), right.get(key)
        rows.append({"key": list(key), "status": {"base": None if a is None else a["status"],
                                                     "branch": None if b is None else b["status"]},
                     "frames": {"base": None if a is None else a.get("frame_path"),
                                "branch": None if b is None else b.get("frame_path")}})
    return {"schema": 1, "rows": rows}
```

The HTML viewer uses relative links only and displays base and branch frames, assertion differences, event timing, and missing records. It aligns by `case_id`, zero-based `replica`, and `step_id`, then shows frame hashes. It does not declare a winner or convert missing evidence to zero.

- [ ] **Step 5  Test tampering, rollback, and viewer output**

Cover modified seed bytes, symlink insertion, destination collision, wrong parent generation, missing base record, missing branch record, differing frame dimensions, and a relative-path assertion. Run `python3 -B -m unittest discover -s tests -p 'test_experience_checkpoints.py' -v && python3 -B -m unittest discover -s tests -p 'test_experience_divergence.py' -v`.

Expected result is PASS with a local `divergence.html` that contains no absolute path or credential. A mismatch remains visible as `missing`, `changed`, or `failed`.

- [ ] **Step 6  Commit branch and viewer support**

```bash
git add scripts/experience/checkpoints.py scripts/experience/divergence.py tests/test_experience_checkpoints.py tests/test_experience_divergence.py tests/fixtures/experience/seed-state
git commit -m "feat(experience): add seeded branches and divergence viewer"
```

Rollback removes only mock checkpoint directories and the viewer. Never remove a session directory as part of rollback.

<a id="i56"></a>
<a id="i79"></a>
### Task 6  UI profile matrix and platform comparison

**Files:**
- Create `scripts/experience/matrix.py`
- Create `scripts/experience/platform_compare.py`
- Create `tests/test_experience_matrix.py`
- Create `tests/test_experience_platform_compare.py`
- Create `tests/fixtures/experience/platform-trees.json`

- [ ] **Step 1  Write failing matrix and comparison tests**

```python
import unittest

from scripts.experience.matrix import expand_profiles
from scripts.experience.platform_compare import compare_runs
from tests.fixtures.experience.support import make_android_run, make_ios_run_without_tree

class MatrixAndComparisonTests(unittest.TestCase):
    def test_matrix_is_explicit_cartesian_product_in_stable_order(self):
        rows = expand_profiles({"locale": ["en-US", "pt-BR"], "font_scale": [1.0, 1.25],
                                "theme": ["light"], "viewport": [[402, 874]]})
        self.assertEqual([row["id"] for row in rows], ["en-US-1.0-light-402x874", "en-US-1.25-light-402x874",
                                                         "pt-BR-1.0-light-402x874", "pt-BR-1.25-light-402x874"])

    def test_comparison_reports_missing_accessibility_evidence_without_a_zero(self):
        result = compare_runs(make_android_run(), make_ios_run_without_tree())
        self.assertEqual(result["accessibility"]["status"], "inconclusive")
        self.assertIn("missing tree", result["accessibility"]["reason"])
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_matrix.py' -v && python3 -B -m unittest discover -s tests -p 'test_experience_platform_compare.py' -v`.

Expected result is an import failure before the modules exist.

- [ ] **Step 3  Implement explicit profile expansion**

```python
PROFILE_KEYS = ("locale", "font_scale", "theme", "viewport")

def expand_profiles(matrix):
    if set(matrix) != set(PROFILE_KEYS):
        raise ValueError("locale, font_scale, theme, and viewport are required")
    rows = []
    for locale, scale, theme, viewport in itertools.product(*(matrix[key] for key in PROFILE_KEYS)):
        if not isinstance(locale, str) or not isinstance(theme, str) or scale <= 0:
            raise ValueError("profile values are invalid")
        width, height = viewport
        if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
            raise ValueError("viewport must be positive integer dimensions")
        rows.append({"id": f"{locale}-{scale:g}-{theme}-{width}x{height}",
                     "locale": locale, "font_scale": scale, "theme": theme,
                     "viewport": [width, height]})
    return rows
```

The runner requires every profile field and records the exact applied profile in each frame and assertion record. It refuses a hidden default, duplicate ID, unsupported locale, invalid font scale, or ambiguous viewport. Profile application is delegated to the backend adapter and is never inferred from a screenshot.

- [ ] **Step 4  Implement bounded cross-platform comparison**

Normalize trees to `test_id`, role, visible, enabled, bounds, and an allowlisted label hash. Compare behavior by assertion ID and status. Compare visual evidence by frame path, dimensions, SHA-256, and a pixel-diff summary from the existing image decoder. Preserve `passed`, `failed`, `inconclusive`, and `blocked` separately. Do not aggregate a platform score or claim superiority.

- [ ] **Step 5  Test accessibility, behavior, and visual boundaries**

Cover missing tree, duplicate test IDs, offscreen nodes, hidden nodes, different bounds, changed screenshot bytes, dimension mismatch, missing frame, failed tap, and a platform-specific target override. Run `python3 -B -m unittest discover -s tests -p 'test_experience_matrix.py' -v && python3 -B -m unittest discover -s tests -p 'test_experience_platform_compare.py' -v`.

Expected result is PASS. The report names the exact mismatch and evidence gap. It never emits zero for missing or unmeasured accessibility, behavior, or visual data.

- [ ] **Step 6  Commit matrix and comparison support**

```bash
git add scripts/experience/matrix.py scripts/experience/platform_compare.py tests/test_experience_matrix.py tests/test_experience_platform_compare.py tests/fixtures/experience/platform-trees.json
git commit -m "feat(experience): add UI profile and platform comparison"
```

Rollback removes only profile expansion and comparison reporting. Retained run records stay valid because the schema is versioned.

<a id="i74"></a>
### Task 7  Independent viewer frame pacing

**Files:**
- Create `scripts/experience/viewer_pacing.py`
- Create `tests/test_experience_viewer_pacing.py`
- Read `research/ios-sim-linux/p2/live-display/viewer.py` and `docs/development-viewer.md`

- [ ] **Step 1  Write failing pacing tests**

```python
import unittest

from tests.fixtures.experience.support import FakeClock, FakeFrameSource
from scripts.experience.viewer_pacing import FramePacer

class ViewerPacingTests(unittest.TestCase):
    def test_pacer_emits_newest_frame_at_fixed_cadence_without_input_dispatch(self):
        source = FakeFrameSource([(1, 0.00), (2, 0.01), (3, 0.02), (4, 0.05)])
        pacer = FramePacer(source, fps=20, clock=FakeClock())
        frames = list(pacer.sample_until(0.11))
        self.assertEqual([frame.seq for frame in frames], [1, 3, 4])
        self.assertEqual(source.input_calls, [])

    def test_pacer_refuses_non_monotonic_sequence(self):
        with self.assertRaisesRegex(ValueError, "monotonic"):
            list(FramePacer(FakeFrameSource([(2, 0), (1, 0.1)]), fps=30,
                            clock=FakeClock()).sample_until(0.2))
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_viewer_pacing.py' -v`.

Expected result is an import failure before the pacer exists.

- [ ] **Step 3  Implement a read-only frame source and pacer**

```python
class FramePacer:
    def __init__(self, source, *, fps, clock):
        if not 1 <= fps <= 120:
            raise ValueError("fps must be between 1 and 120")
        self.source, self.period, self.clock = source, 1.0 / fps, clock
        self.last_seq = 0

    def sample_until(self, duration):
        deadline, next_at = self.clock.now() + duration, self.clock.now()
        while next_at < deadline:
            self.clock.sleep(max(0, next_at - self.clock.now()))
            frame = self.source.latest()
            if frame.seq <= self.last_seq:
                raise ValueError("frame sequence is not monotonic")
            self.last_seq = frame.seq
            yield frame
            next_at += self.period
```

The viewer consumes a read-only framebuffer or local frame endpoint and never writes HID input, starts a session, chooses a device, or changes the controls crop. It drops stale frames rather than queueing unbounded work. Frame records include sequence, source timestamp, display timestamp, age, and dropped count.

- [ ] **Step 4  Test slow source, missing frame, sequence reset, and bounded queue**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_viewer_pacing.py' -v`.

Expected result is PASS with explicit `unavailable` or `stale` status for missing frames. The viewer does not turn an absent frame into a screenshot or action result.

- [ ] **Step 5  Commit viewer pacing separately**

```bash
git add scripts/experience/viewer_pacing.py tests/test_experience_viewer_pacing.py
git commit -m "feat(experience): add independent viewer frame pacing"
```

Rollback removes only the sampler. The existing live viewer and control path remain unchanged.

<a id="i75"></a>
### Task 8  Seeded parallel scenarios and deterministic HTTP replay

**Files:**
- Create `scripts/experience/http_replay.py`
- Create `scripts/experience/scenarios.py`
- Create `tests/test_experience_scenarios.py`
- Create `tests/fixtures/experience/http/guest-home.jsonl`

- [ ] **Step 1  Write failing seed and replay tests**

```python
import unittest
from pathlib import Path

from scripts.experience.http_replay import ReplayTransport
from scripts.experience.scenarios import Scenario, run_parallel
from tests.fixtures.experience.support import fixture_transport

class ScenarioTests(unittest.TestCase):
    def test_http_replay_matches_request_without_network(self):
        transport = ReplayTransport.from_jsonl(Path("tests/fixtures/experience/http/guest-home.jsonl"))
        response = transport.request("GET", "/mobile/config", headers={"X-App": "fixture"})
        self.assertEqual(response.status, 200)
        self.assertEqual(transport.network_calls, 0)

    def test_parallel_scenarios_are_seeded_and_sorted(self):
        cases = [Scenario("guest.home", seed=4, replica=1), Scenario("guest.home", seed=4, replica=0)]
        first = run_parallel(cases, workers=2, transport_factory=fixture_transport)
        second = run_parallel(cases, workers=2, transport_factory=fixture_transport)
        self.assertEqual([row["replica"] for row in first], [0, 1])
        self.assertEqual(first, second)
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_scenarios.py' -v`.

Expected result is an import failure before the scenario runner exists.

- [ ] **Step 3  Implement deterministic request matching**

```python
def derive_seed(seed, case_id, replica):
    digest = hashlib.sha256(f"{seed}:{case_id}:{replica}".encode()).digest()
    return int.from_bytes(digest[:8], "big")

class ReplayTransport:
    def __init__(self, rows):
        self.rows, self.index, self.network_calls = rows, 0, 0

    def request(self, method, path, *, headers=None, body=None):
        if self.index >= len(self.rows):
            raise AssertionError("unexpected HTTP request")
        row = self.rows[self.index]
        if (method, path) != (row["request"]["method"], row["request"]["path"]):
            raise AssertionError("HTTP request diverged from recording")
        self.index += 1
        return Response(row["response"]["status"], row["response"].get("headers", {}), row["response"].get("body", {}))
```

The JSONL fixture contains method, path template, selected safe request headers, status, safe response headers, and a synthetic body. Query values, auth, cookies, and real hostnames are rejected at fixture load. Any request not in the recording fails. The runner creates one transport and one seeded state per replica, runs at most the declared worker count, sorts results by case ID and replica, and never contacts the network.

- [ ] **Step 4  Test parallel isolation and determinism**

Cover duplicate replica IDs, different seed identities, request order mismatch, exhausted recording, malformed fixture, hidden network fallback, worker exception capture, and stable output under one worker versus two workers. Run `python3 -B -m unittest discover -s tests -p 'test_experience_scenarios.py' -v`.

Expected result is PASS. A worker failure produces one failed record with a relative diagnostic and does not contaminate another replica.

- [ ] **Step 5  Commit seeded scenarios**

```bash
git add scripts/experience/http_replay.py scripts/experience/scenarios.py tests/test_experience_scenarios.py tests/fixtures/experience/http/guest-home.jsonl
git commit -m "feat(experience): add seeded parallel mock scenarios"
```

Rollback removes the mock runner and fixtures. No live backend is changed.

<a id="i77"></a>
### Task 9  Observed screen graph and unexplored actions

**Files:**
- Create `scripts/experience/screen_graph.py`
- Create `tests/test_experience_screen_graph.py`
- Create `tests/fixtures/experience/screen-snapshots.jsonl`

- [ ] **Step 1  Write failing graph tests**

```python
import unittest
from scripts.experience.screen_graph import Graph

class GraphTests(unittest.TestCase):
    def test_graph_adds_visible_actions_and_keeps_unknown_actions_unexplored(self):
        graph = Graph()
        graph.observe({"screen": "login", "nodes": [{"testId": "login-guest-cta", "role": "button", "visible": True, "enabled": True, "clickable": True},
                                                         {"testId": "hidden", "role": "button", "visible": False}]})
        assert graph.unexplored("login") == ["tap:login-guest-cta"]
        graph.transition("login", "tap:login-guest-cta", "login")
        assert graph.unexplored("login") == []

    def test_graph_never_invents_coordinate_actions(self):
        graph = Graph()
        graph.observe({"screen": "home", "nodes": [{"role": "button", "visible": True, "frame": [0, 0, 10, 10]}]})
        assert graph.unexplored("home") == []
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_screen_graph.py' -v`.

Expected result is an import failure before the graph exists.

- [ ] **Step 3  Implement observed-only graph construction**

```python
import hashlib
import json

class Graph:
    def __init__(self):
        self.nodes, self.edges, self.visited = {}, [], set()

    def observe(self, snapshot):
        visible = [node for node in snapshot.get("nodes", [])
                   if node.get("visible") is True and node.get("enabled") is True
                   and node.get("clickable") is True and node.get("testId")]
        fingerprint = hashlib.sha256(json.dumps(
            sorted((node["testId"], node.get("role"), node.get("enabled", True)) for node in visible),
            separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        self.nodes.setdefault(snapshot["screen"], {"fingerprint": fingerprint, "actions": set()})
        self.nodes[snapshot["screen"]]["actions"].update(f"tap:{node['testId']}" for node in visible)

    def unexplored(self, screen):
        return sorted(action for action in self.nodes.get(screen, {"actions": set()})["actions"]
                      if (screen, action) not in self.visited)

    def transition(self, screen, action, destination):
        if action not in self.nodes[screen]["actions"] or destination not in self.nodes:
            raise ValueError("unobserved transition")
        self.visited.add((screen, action))
        self.edges.append((screen, action, destination))
```

The graph records only screens actually observed and actions exposed by visible enabled semantic nodes. It does not infer hidden routes, coordinates, labels not present in the snapshot, or actions from a language model. Every edge stores source fingerprint, action, target fingerprint if observed, status, and frame path.

- [ ] **Step 4  Test duplicate nodes, dynamic labels, failed transitions, and graph serialization**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_screen_graph.py' -v`.

Expected result is PASS with stable JSON ordering and explicit unexplored actions. A missing tree is an observation failure, not an empty screen.

- [ ] **Step 5  Commit screen graph support**

```bash
git add scripts/experience/screen_graph.py tests/test_experience_screen_graph.py tests/fixtures/experience/screen-snapshots.jsonl
git commit -m "feat(experience): record observed screen graph"
```

Rollback removes graph generation only. Recorded snapshots remain usable by the flight recorder.

<a id="i78"></a>
### Task 10  Bug minimization in disposable mocks

**Files:**
- Create `scripts/experience/minimize.py`
- Create `tests/test_experience_minimize.py`
- Create `tests/fixtures/experience/failing-case.json`

- [ ] **Step 1  Write failing minimizer tests**

```python
from scripts.experience.minimize import minimize_case
from tests.fixtures.experience.support import fixture_predicate

import unittest

class MinimizeTests(unittest.TestCase):
    def test_minimizer_preserves_failure_and_seed(self):
        case = json.loads(Path("tests/fixtures/experience/failing-case.json").read_text())
        result = minimize_case(case, predicate=fixture_predicate, max_runs=20)
        assert result["seed"] == case["seed"]
        assert len(result["flow"]["steps"]) < len(case["flow"]["steps"])
        assert fixture_predicate(result) is True
        assert result["environment"] == "disposable-mock"

    def test_minimizer_refuses_live_backend(self):
        case = {"environment": "linux-sim", "flow": {"steps": []}, "seed": 1}
        with self.assertRaisesRegex(ValueError, "disposable"):
            minimize_case(case, predicate=lambda _: True, max_runs=2)
```

- [ ] **Step 2  Run focused tests and verify they fail**

Run `python3 -B -m unittest discover -s tests -p 'test_experience_minimize.py' -v`.

Expected result is an import failure before the minimizer exists.

- [ ] **Step 3  Implement bounded delta debugging**

```python
import copy

def minimize_case(case, *, predicate, max_runs):
    if case.get("environment") != "disposable-mock":
        raise ValueError("minimization requires a disposable mock")
    candidate = copy.deepcopy(case)
    if max_runs < 2 or not predicate(candidate) or not predicate(candidate):
        raise ValueError("original failure did not reproduce twice")
    runs = 2
    changed = True
    while changed and runs + 2 <= max_runs:
        changed = False
        steps = candidate["flow"].get("steps", [])
        for index in range(len(steps)):
            trial = copy.deepcopy(candidate)
            del trial["flow"]["steps"][index]
            if runs + 2 > max_runs:
                break
            runs += 2
            first, second = predicate(trial), predicate(trial)
            if first and second:
                candidate, changed = trial, True
                break
    candidate["minimization"] = {"runs": runs, "seed": candidate["seed"]}
    return candidate
```

Bind the predicate to the original failing assertion ID, error category and screen. A validation error, a skipped assertion or a different failure returns false. The predicate must replay against the seeded HTTP and UI mocks and return the same result twice before a candidate is accepted. The minimizer may remove flow steps, mock responses, or irrelevant tree nodes in separate passes. It never opens a device, calls a live URL, reads credentials, or edits the source flow. Every accepted reduction retains the original seed and a relative reproduction fixture.

- [ ] **Step 4  Test boundedness and failure preservation**

Cover no removable step, max-run exhaustion, nondeterministic predicate, missing seed, malformed case, credential-like fixture values, and output size limits. Run `python3 -B -m unittest discover -s tests -p 'test_experience_minimize.py' -v`.

Expected result is PASS. The minimized case is smaller and still fails under the same mock predicate. If determinism cannot be proven, the command returns `inconclusive` and preserves the original failure bundle.

- [ ] **Step 5  Commit minimization**

```bash
git add scripts/experience/minimize.py tests/test_experience_minimize.py tests/fixtures/experience/failing-case.json
git commit -m "feat(experience): minimize failures in disposable mocks"
```

Rollback removes only the minimizer. Original failure bundles are immutable and remain available for manual inspection.

## Verification and handoff

- [ ] Run all focused tests together with `python3 -B -m unittest discover -s tests -p 'test_experience_*.py' -v`.
- [ ] Run the complete Python suite with `python3 -m unittest discover -s tests -v`.
- [ ] Run `python3 -m compileall -q scripts/experience` and `git diff --check`.
- [ ] Run `cargo fmt --check` and `cargo test --locked` after the sessions owner wires `ashnazg run --execute PATH` to the readiness verifier.
- [ ] Verify every generated artifact has schema 1, the complete identity fields, relative diagnostics, and an explicit status.
- [ ] Verify no test opens a real simulator, calls ADB, contacts a network, reads a credential, invokes an LLM, or changes the host.
- [ ] Verify failure bundles contain no secret substring, absolute path, raw query, authorization header, cookie, request body, or unbounded log.
- [ ] Verify comparison output distinguishes missing, failed, blocked, and inconclusive evidence and does not produce a winner score.

Expected integrated result is a passing deterministic mock suite and a launch-boundary contract that reports readiness only after a trusted app and exact resolved target are observed. The test suite must fail if any implementation silently falls back to a live backend, auto-accepts human input, invents an action, or treats missing evidence as zero.

Failure handling keeps the last complete receipt, writes a bounded failure bundle, and reports the first failing step plus relative diagnostics. A recorder overflow is a recorder failure, not a passing run. A stale session generation blocks the worker. A missing frame or accessibility tree remains inconclusive. A viewer pacing failure does not affect guest control.

Commit boundaries follow the repository's recent scoped `fix(...)` history while keeping each feature independently revertible.

1. `feat(experience): add read-only worker grid and human handoff`
2. `feat(experience): verify trusted app readiness`
3. `feat(experience): add bounded redacted flight recorder`
4. `feat(experience): add deterministic flow replay and export`
5. `feat(experience): add seeded branches and divergence viewer`
6. `feat(experience): add UI profile and platform comparison`
7. `feat(experience): add independent viewer frame pacing`
8. `feat(experience): add seeded parallel mock scenarios`
9. `feat(experience): record observed screen graph`
10. `feat(experience): minimize failures in disposable mocks`

If a slice fails review, select its exact subject from `git log --oneline`, revert that exact SHA with the normal Git revert operation, rerun the focused unittest module, and leave all other artifacts and session state intact. No push, PR, device run, or network publication is part of this plan.
