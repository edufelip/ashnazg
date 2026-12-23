"""Unit and archive round-trip tests for scripts.repro_bundle (C05)."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any

from scripts import repro_bundle
from scripts.repro_bundle import LocalArchiveAdapter, MANIFEST_NAME, MAX_MEMBERS, run


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RecordingAdapter:
    """In-memory recording fake implementing ReproBundleAdapter."""

    def __init__(
        self,
        *,
        offline_only: bool = True,
        files: dict[str, bytes] | None = None,
        fail_on: str | None = None,
        override_open_handle: dict[str, Any] | None = None,
        close_result: Any = True,
    ) -> None:
        self.offline_only = offline_only
        self.files: dict[str, bytes] = dict(files or {})
        self.archives: dict[str, list[dict[str, Any]]] = {}
        self.extracted: dict[str, bytes] = {}
        self.calls: list[tuple[Any, ...]] = []
        self.fail_on = fail_on
        self.override_open_handle = override_open_handle
        self.close_result = close_result
        self.sentinel_workspace = {"workspace_id": "sentinel-ws", "session_id": "sentinel-sess"}
        self.closed_workspaces: list[str] = []

    def open_workspace(self, workspace_id: str) -> dict[str, Any]:
        self.calls.append(("open_workspace", workspace_id))
        if self.fail_on == "open_workspace":
            raise RuntimeError("boom on open")
        if self.override_open_handle is not None:
            return dict(self.override_open_handle)
        return {"workspace_id": workspace_id, "session_id": f"sess-{workspace_id}"}

    def read_member(self, workspace: dict[str, Any], relpath: str) -> bytes:
        self.calls.append(("read_member", workspace["workspace_id"], relpath))
        if self.fail_on == "read_member":
            raise RuntimeError("boom on read_member")
        return self.files[relpath]

    def write_archive(
        self,
        workspace: dict[str, Any],
        archive_name: str,
        entries: list[tuple[str, bytes]],
    ) -> str:
        self.calls.append(("write_archive", workspace["workspace_id"], archive_name, [n for n, _ in entries]))
        if self.fail_on == "write_archive":
            raise RuntimeError("boom on write_archive")
        self.archives[archive_name] = [
            {"name": name, "is_regular": True, "is_link": False, "data": data}
            for name, data in entries
        ]
        blob = b"".join(name.encode("utf-8") + b"\0" + data for name, data in entries)
        return _sha256(blob)

    def read_archive(self, workspace: dict[str, Any], archive_name: str) -> list[dict[str, Any]]:
        self.calls.append(("read_archive", workspace["workspace_id"], archive_name))
        if self.fail_on == "read_archive":
            raise RuntimeError("boom on read_archive")
        return [dict(item) for item in self.archives[archive_name]]

    def extract_member(self, workspace: dict[str, Any], relpath: str, data: bytes) -> bool:
        self.calls.append(("extract_member", workspace["workspace_id"], relpath))
        if self.fail_on == "extract_member":
            raise RuntimeError("boom on extract_member")
        self.extracted[relpath] = data
        return True

    def close_workspace(self, workspace: dict[str, Any]) -> bool:
        self.calls.append(("close_workspace", workspace["workspace_id"]))
        self.closed_workspaces.append(workspace["workspace_id"])
        if self.fail_on == "close_workspace":
            raise RuntimeError("boom on close_workspace")
        return self.close_result


def _export_request(
    *,
    apk_sha256: str,
    workspace_id: str = "ws-export",
    archive_name: str = "bundle.tar",
    events: list[dict[str, Any]] | None = None,
    expected_state: dict[str, Any] | None = None,
    source_run_id: str = "run-orig-1",
) -> dict[str, Any]:
    return {
        "schema": 1,
        "mode": "export",
        "workspace_id": workspace_id,
        "archive_name": archive_name,
        "case_id": "case-c05",
        "source_run_id": source_run_id,
        "tool_revisions": {"ashnazg": "0.1.0", "maestro": "1.39.0"},
        "allow_files": [
            {"alias": "seed", "relpath": "inputs/seed.json"},
            {"alias": "flow", "relpath": "flows/smoke.yaml"},
        ],
        "private_dependencies": [
            {"alias": "app.apk", "sha256": apk_sha256, "kind": "android_apk"},
        ],
        "events": events if events is not None else [{"kind": "action", "id": "tap-1"}],
        "expected_state": expected_state if expected_state is not None else {"screen": "home"},
    }


class TestReproBundle(unittest.TestCase):
    def setUp(self) -> None:
        self.seed_bytes = b'{"user":"fixture"}\n'
        self.flow_bytes = b"appId: com.ashnazg.fixture\n---\n- launchApp\n"
        self.apk_digest = _sha256(b"private-apk-placeholder")

    def test_worked_example_export_and_inspect(self) -> None:
        adapter = RecordingAdapter(files={
            "inputs/seed.json": self.seed_bytes,
            "flows/smoke.yaml": self.flow_bytes,
        })
        export_result = run(_export_request(apk_sha256=self.apk_digest), adapter)
        self.assertEqual(export_result["outcome"], "passed")
        self.assertEqual(export_result["bundled_aliases"], ["seed", "flow"])
        self.assertEqual([d["alias"] for d in export_result["private_dependencies"]], ["app.apk"])
        self.assertEqual(export_result["member_count"], 3)
        self.assertEqual(export_result["cleanup"], "verified")
        self.assertEqual(export_result["live_execution"], "not_performed")

        # Default mode omits "mode" and must inspect only (zero extractions).
        inspect_result = run(
            {
                "schema": 1,
                "workspace_id": "ws-inspect",
                "archive_name": "bundle.tar",
            },
            adapter,
        )
        self.assertEqual(inspect_result["mode"], "inspect")
        self.assertEqual(inspect_result["verified"], ["seed", "flow"])
        self.assertEqual(inspect_result["required_inputs"], ["app.apk"])
        self.assertEqual(inspect_result["extracted"], [])
        self.assertEqual(inspect_result["outcome"], "inconclusive")
        self.assertEqual(inspect_result["reason"], "missing_required_inputs")
        self.assertEqual(inspect_result["cleanup"], "verified")
        self.assertEqual([c for c in adapter.calls if c[0] == "extract_member"], [])

    def test_cross_directory_independence_and_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as root_a, tempfile.TemporaryDirectory() as root_b:
            export_adapter = LocalArchiveAdapter(root_a)
            ws_a = export_adapter.open_workspace("ws-a")
            ws_a_path = Path(ws_a["path"])
            (ws_a_path / "inputs").mkdir(mode=0o700)
            (ws_a_path / "flows").mkdir(mode=0o700)
            (ws_a_path / "inputs" / "seed.json").write_bytes(self.seed_bytes)
            (ws_a_path / "flows" / "smoke.yaml").write_bytes(self.flow_bytes)

            req_a = _export_request(apk_sha256=self.apk_digest, workspace_id="ws-a", archive_name="repro.tar")
            res1 = run(req_a, export_adapter)
            res2 = run({**req_a, "archive_name": "repro-2.tar"}, export_adapter)
            self.assertEqual(res1["outcome"], "passed")
            self.assertEqual(res2["outcome"], "passed")
            # Determinism across two independent exports.
            self.assertEqual(res1["archive_sha256"], res2["archive_sha256"])
            bytes1 = (ws_a_path / "repro.tar").read_bytes()
            bytes2 = (ws_a_path / "repro-2.tar").read_bytes()
            self.assertEqual(bytes1, bytes2)

            # Copy only the archive to root_b, then remove root_a completely.
            import_adapter = LocalArchiveAdapter(root_b)
            ws_b = import_adapter.open_workspace("ws-b")
            ws_b_path = Path(ws_b["path"])
            shutil.copyfile(ws_a_path / "repro.tar", ws_b_path / "repro.tar")
            shutil.rmtree(root_a)
            self.assertFalse(Path(root_a).exists())

            # Import without private APK: reports missing input and extracts nothing.
            missing_res = run(
                {
                    "schema": 1,
                    "mode": "import",
                    "workspace_id": "ws-b",
                    "archive_name": "repro.tar",
                },
                import_adapter,
            )
            self.assertEqual(missing_res["outcome"], "inconclusive")
            self.assertEqual(missing_res["reason"], "missing_required_inputs")
            self.assertEqual(missing_res["verified"], ["seed", "flow"])
            self.assertEqual(missing_res["required_inputs"], ["app.apk"])
            self.assertEqual(missing_res["extracted"], [])
            self.assertFalse((ws_b_path / "inputs" / "seed.json").exists())

            # Import with matching APK digest: extracts verified members and allows offline replay.
            ok_res = run(
                {
                    "schema": 1,
                    "mode": "import",
                    "workspace_id": "ws-b",
                    "archive_name": "repro.tar",
                    "provided_inputs": {"app.apk": self.apk_digest},
                    "offline_replay": True,
                },
                import_adapter,
            )
            self.assertEqual(ok_res["outcome"], "passed")
            self.assertIsNone(ok_res["reason"])
            self.assertEqual(ok_res["verified"], ["seed", "flow"])
            self.assertEqual(ok_res["required_inputs"], [])
            self.assertEqual(ok_res["extracted"], ["seed", "flow"])
            self.assertEqual(ok_res["offline_replay"], "passed")
            self.assertEqual((ws_b_path / "inputs" / "seed.json").read_bytes(), self.seed_bytes)
            self.assertEqual((ws_b_path / "flows" / "smoke.yaml").read_bytes(), self.flow_bytes)

    def test_missing_apk_and_digest_mismatch_never_extract(self) -> None:
        adapter = RecordingAdapter(files={
            "inputs/seed.json": self.seed_bytes,
            "flows/smoke.yaml": self.flow_bytes,
        })
        run(_export_request(apk_sha256=self.apk_digest), adapter)

        wrong_res = run(
            {
                "schema": 1,
                "mode": "import",
                "workspace_id": "ws-import",
                "archive_name": "bundle.tar",
                "provided_inputs": {"app.apk": "0" * 64},
            },
            adapter,
        )
        self.assertEqual(wrong_res["outcome"], "failed")
        self.assertEqual(wrong_res["reason"], "dependency_digest_mismatch")
        self.assertEqual(wrong_res["extracted"], [])
        self.assertEqual([c for c in adapter.calls if c[0] == "extract_member"], [])

    def test_tampered_member_rejects_entire_bundle_before_extraction(self) -> None:
        adapter = RecordingAdapter(files={
            "inputs/seed.json": self.seed_bytes,
            "flows/smoke.yaml": self.flow_bytes,
        })
        run(_export_request(apk_sha256=self.apk_digest), adapter)
        # Tamper a single byte in the second member (flow).
        for entry in adapter.archives["bundle.tar"]:
            if entry["name"] == "flows/smoke.yaml":
                entry["data"] = entry["data"] + b" "

        res = run(
            {
                "schema": 1,
                "mode": "import",
                "workspace_id": "ws-import",
                "archive_name": "bundle.tar",
                "provided_inputs": {"app.apk": self.apk_digest},
            },
            adapter,
        )
        self.assertEqual(res["outcome"], "failed")
        self.assertEqual(res["reason"], "tampered_member")
        self.assertEqual(res["extracted"], [])
        self.assertEqual(adapter.extracted, {})
        self.assertEqual([c for c in adapter.calls if c[0] == "extract_member"], [])

    def test_unsafe_archive_members_and_limits_fail_closed(self) -> None:
        base_adapter = RecordingAdapter(files={
            "inputs/seed.json": self.seed_bytes,
            "flows/smoke.yaml": self.flow_bytes,
        })
        run(_export_request(apk_sha256=self.apk_digest), base_adapter)
        good_entries = base_adapter.archives["bundle.tar"]

        cases = [
            ("traversal", [*good_entries, {"name": "../escape", "is_regular": True, "is_link": False, "data": b"x"}], "unsafe_archive_member"),
            ("absolute", [*good_entries, {"name": "/etc/passwd", "is_regular": True, "is_link": False, "data": b"x"}], "unsafe_archive_member"),
            ("symlink", [*good_entries, {"name": "link", "is_regular": False, "is_link": True, "data": b""}], "unsafe_archive_member"),
            ("duplicate", [*good_entries, dict(good_entries[1])], "unsafe_archive_member"),
            ("extra_unlisted", [*good_entries, {"name": "extra.txt", "is_regular": True, "is_link": False, "data": b"x"}], "manifest_member_mismatch"),
            ("missing_member", [good_entries[0], good_entries[1]], "manifest_member_mismatch"),
            (
                "too_many_members",
                [{"name": f"f{i}.txt", "is_regular": True, "is_link": False, "data": b"x"} for i in range(MAX_MEMBERS + 1)],
                "archive_limit_exceeded",
            ),
            (
                "file_too_large",
                [{"name": "big.bin", "is_regular": True, "is_link": False, "data": b"a" * (repro_bundle.MAX_FILE_BYTES + 1)}],
                "archive_limit_exceeded",
            ),
        ]
        for label, entries, expected_reason in cases:
            with self.subTest(label=label):
                adapter = RecordingAdapter()
                adapter.archives["bad.tar"] = entries
                res = run(
                    {
                        "schema": 1,
                        "mode": "import",
                        "workspace_id": "ws-bad",
                        "archive_name": "bad.tar",
                        "provided_inputs": {"app.apk": self.apk_digest},
                    },
                    adapter,
                )
                self.assertEqual(res["outcome"], "failed")
                self.assertEqual(res["reason"], expected_reason)
                self.assertEqual(res["extracted"], [])
                self.assertEqual([c for c in adapter.calls if c[0] == "extract_member"], [])

    def test_adapter_failure_cleanup_and_sentinel_preservation(self) -> None:
        # Failure after open_workspace closes only acquired workspace; sentinel survives.
        adapter = RecordingAdapter(
            files={"inputs/seed.json": self.seed_bytes, "flows/smoke.yaml": self.flow_bytes},
            fail_on="read_member",
        )
        res = run(_export_request(apk_sha256=self.apk_digest, workspace_id="ws-fail"), adapter)
        self.assertEqual(res["outcome"], "inconclusive")
        self.assertEqual(res["reason"], "adapter_error")
        self.assertEqual(res["cleanup"], "verified")
        self.assertEqual(adapter.calls, [
            ("open_workspace", "ws-fail"),
            ("read_member", "ws-fail", "inputs/seed.json"),
            ("close_workspace", "ws-fail"),
        ])
        self.assertNotIn("sentinel-ws", adapter.closed_workspaces)

        # Mismatched handle returned by open_workspace must NEVER close sentinel.
        mismatched = RecordingAdapter(override_open_handle={"workspace_id": "sentinel-ws", "session_id": "sentinel-sess"})
        res_mismatch = run(_export_request(apk_sha256=self.apk_digest, workspace_id="ws-req"), mismatched)
        self.assertEqual(res_mismatch["outcome"], "failed")
        self.assertEqual(res_mismatch["reason"], "invalid_workspace_handle")
        self.assertEqual(res_mismatch["cleanup"], "failed")
        self.assertEqual(mismatched.closed_workspaces, [])

        # Non-bool truthy close_workspace fails cleanup.
        truthy_close = RecordingAdapter(
            files={"inputs/seed.json": self.seed_bytes, "flows/smoke.yaml": self.flow_bytes},
            close_result=1,
        )
        res_truthy = run(_export_request(apk_sha256=self.apk_digest), truthy_close)
        self.assertEqual(res_truthy["outcome"], "failed")
        self.assertEqual(res_truthy["reason"], "cleanup_failed")
        self.assertEqual(res_truthy["cleanup"], "failed")

        # open_workspace exception leaves cleanup unknown and outcome inconclusive.
        open_fail = RecordingAdapter(fail_on="open_workspace")
        res_open = run(_export_request(apk_sha256=self.apk_digest), open_fail)
        self.assertEqual(res_open["outcome"], "inconclusive")
        self.assertEqual(res_open["reason"], "adapter_error")
        self.assertEqual(res_open["cleanup"], "unknown")
        self.assertEqual(open_fail.closed_workspaces, [])

    def test_confirmed_failure_precedes_cleanup_failure(self) -> None:
        adapter = RecordingAdapter(
            files={"inputs/seed.json": self.seed_bytes, "flows/smoke.yaml": self.flow_bytes},
            close_result=False,
        )
        run(_export_request(apk_sha256=self.apk_digest), adapter)
        for entry in adapter.archives["bundle.tar"]:
            if entry["name"] == "inputs/seed.json":
                entry["data"] = b"corrupt"
        res = run(
            {
                "schema": 1,
                "mode": "import",
                "workspace_id": "ws-import",
                "archive_name": "bundle.tar",
                "provided_inputs": {"app.apk": self.apk_digest},
            },
            adapter,
        )
        self.assertEqual(res["outcome"], "failed")
        self.assertEqual(res["reason"], "tampered_member")
        self.assertEqual(res["cleanup"], "failed")

    def test_live_and_offline_guardrails(self) -> None:
        non_offline = RecordingAdapter(offline_only=False)
        with self.assertRaisesRegex(ValueError, "offline_only"):
            run(_export_request(apk_sha256=self.apk_digest), non_offline)

        with self.assertRaises(ValueError):
            run(_export_request(apk_sha256=self.apk_digest), non_offline, live="yes")  # type: ignore[arg-type]

        # live=True requires fresh run_id distinct from source_run_id and explicit scope.
        with self.assertRaises(ValueError):
            run(
                {
                    "schema": 1,
                    "mode": "inspect",
                    "workspace_id": "ws-live",
                    "archive_name": "bundle.tar",
                    "source_run_id": "run-1",
                    "run_id": "run-1",
                    "scope": "read_only",
                },
                non_offline,
                live=True,
            )
        with self.assertRaises(ValueError):
            run(
                {
                    "schema": 1,
                    "mode": "inspect",
                    "workspace_id": "ws-live",
                    "archive_name": "bundle.tar",
                    "run_id": "run-2",
                },
                non_offline,
                live=True,
            )

    def test_redacts_secrets_from_events_and_expected_state(self) -> None:
        adapter = RecordingAdapter(files={
            "inputs/seed.json": self.seed_bytes,
            "flows/smoke.yaml": self.flow_bytes,
        })
        events = [
            {
                "kind": "network",
                "authorization": "Bearer super-secret-token",
                "url": "https://api.example.test/v1/items?token=abc123",
                "message": "api_key=xyz987",
            }
        ]
        expected_state = {
            "screen": "home",
            "password": "my-secret-password",
            "note": "Bearer another-secret",
        }
        res = run(
            _export_request(
                apk_sha256=self.apk_digest,
                events=events,
                expected_state=expected_state,
            ),
            adapter,
        )
        self.assertEqual(res["outcome"], "passed")
        manifest_entry = next(e for e in adapter.archives["bundle.tar"] if e["name"] == MANIFEST_NAME)
        manifest_text = manifest_entry["data"].decode("utf-8")
        self.assertNotIn("super-secret-token", manifest_text)
        self.assertNotIn("abc123", manifest_text)
        self.assertNotIn("xyz987", manifest_text)
        self.assertNotIn("my-secret-password", manifest_text)
        self.assertNotIn("another-secret", manifest_text)
        manifest = json.loads(manifest_text)
        self.assertEqual(manifest["events"][0]["authorization"], "<redacted>")
        self.assertEqual(manifest["expected_state"]["password"], "<redacted>")

    def test_redacts_nested_api_key_and_passwd_keys(self) -> None:
        adapter = RecordingAdapter(files={
            "inputs/seed.json": self.seed_bytes,
            "flows/smoke.yaml": self.flow_bytes,
        })
        events = [
            {
                "kind": "config",
                "nested": {
                    "service_api_key": "EVENT_API_KEY_SECRET_401",
                    "items": [{"user_passwd": "EVENT_PASSWD_SECRET_402"}],
                },
            }
        ]
        expected_state = {
            "screen": "settings",
            "auth": {
                "API_KEY": "EXPECTED_API_KEY_SECRET_403",
                "db_passwd_hash": "EXPECTED_PASSWD_SECRET_404",
            },
        }
        res = run(
            _export_request(
                apk_sha256=self.apk_digest,
                events=events,
                expected_state=expected_state,
            ),
            adapter,
        )
        self.assertEqual(res["outcome"], "passed")
        manifest_entry = next(e for e in adapter.archives["bundle.tar"] if e["name"] == MANIFEST_NAME)
        manifest_text = manifest_entry["data"].decode("utf-8")
        for secret in (
            "EVENT_API_KEY_SECRET_401",
            "EVENT_PASSWD_SECRET_402",
            "EXPECTED_API_KEY_SECRET_403",
            "EXPECTED_PASSWD_SECRET_404",
        ):
            self.assertNotIn(secret, manifest_text)
        manifest = json.loads(manifest_text)
        self.assertEqual(manifest["events"][0]["nested"]["service_api_key"], "<redacted>")
        self.assertEqual(manifest["events"][0]["nested"]["items"][0]["user_passwd"], "<redacted>")
        self.assertEqual(manifest["expected_state"]["auth"]["API_KEY"], "<redacted>")
        self.assertEqual(manifest["expected_state"]["auth"]["db_passwd_hash"], "<redacted>")

    def test_local_adapter_rejects_tar_symlink_member(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            adapter = LocalArchiveAdapter(root)
            ws = adapter.open_workspace("ws-sym")
            archive_path = Path(ws["path"]) / "sym.tar"
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                sym = tarfile.TarInfo(name="evil-link")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/etc/passwd"
                tf.addfile(sym)
            archive_path.write_bytes(buf.getvalue())

            res = run(
                {
                    "schema": 1,
                    "mode": "import",
                    "workspace_id": "ws-sym",
                    "archive_name": "sym.tar",
                },
                adapter,
            )
            self.assertEqual(res["outcome"], "failed")
            self.assertEqual(res["reason"], "unsafe_archive_member")
            self.assertEqual(res["extracted"], [])

    def test_local_adapter_export_oversized_member_fails_with_limit_exceeded(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            adapter = LocalArchiveAdapter(root)
            ws = adapter.open_workspace("ws-big-export")
            ws_path = Path(ws["path"])
            (ws_path / "inputs").mkdir(mode=0o700)
            (ws_path / "flows").mkdir(mode=0o700)
            (ws_path / "inputs" / "seed.json").write_bytes(b"x" * (repro_bundle.MAX_FILE_BYTES + 1))
            (ws_path / "flows" / "smoke.yaml").write_bytes(self.flow_bytes)

            res = run(
                _export_request(apk_sha256=self.apk_digest, workspace_id="ws-big-export", archive_name="big.tar"),
                adapter,
            )
            self.assertEqual(res["outcome"], "failed")
            self.assertEqual(res["reason"], "archive_limit_exceeded")
            self.assertEqual(res["cleanup"], "verified")

    def test_local_adapter_read_archive_enforces_member_count_and_size_limits(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            adapter = LocalArchiveAdapter(root)
            ws = adapter.open_workspace("ws-limits")
            ws_path = Path(ws["path"])

            # Tar with MAX_MEMBERS + 1 entries.
            many_path = ws_path / "many.tar"
            buf_many = io.BytesIO()
            with tarfile.open(fileobj=buf_many, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                for i in range(MAX_MEMBERS + 1):
                    payload = b"x"
                    info = tarfile.TarInfo(name=f"f{i}.txt")
                    info.size = len(payload)
                    info.type = tarfile.REGTYPE
                    tf.addfile(info, io.BytesIO(payload))
            many_path.write_bytes(buf_many.getvalue())

            res_many = run(
                {
                    "schema": 1,
                    "mode": "import",
                    "workspace_id": "ws-limits",
                    "archive_name": "many.tar",
                },
                adapter,
            )
            self.assertEqual(res_many["outcome"], "failed")
            self.assertEqual(res_many["reason"], "archive_limit_exceeded")
            self.assertEqual(res_many["extracted"], [])

            # Tar containing a single member exceeding MAX_FILE_BYTES.
            big_path = ws_path / "big.tar"
            buf_big = io.BytesIO()
            oversized = b"a" * (repro_bundle.MAX_FILE_BYTES + 1)
            with tarfile.open(fileobj=buf_big, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                info = tarfile.TarInfo(name="huge.bin")
                info.size = len(oversized)
                info.type = tarfile.REGTYPE
                tf.addfile(info, io.BytesIO(oversized))
            big_path.write_bytes(buf_big.getvalue())

            res_big = run(
                {
                    "schema": 1,
                    "mode": "import",
                    "workspace_id": "ws-limits",
                    "archive_name": "big.tar",
                },
                adapter,
            )
            self.assertEqual(res_big["outcome"], "failed")
            self.assertEqual(res_big["reason"], "archive_limit_exceeded")
            self.assertEqual(res_big["extracted"], [])

    def test_live_read_rejects_manifest_source_run_id_reuse_when_request_omits_it(self) -> None:
        adapter = RecordingAdapter(
            offline_only=False,
            files={
                "inputs/seed.json": self.seed_bytes,
                "flows/smoke.yaml": self.flow_bytes,
            },
        )
        export_req = _export_request(apk_sha256=self.apk_digest, source_run_id="run-orig-99")
        export_req["run_id"] = "run-export-1"
        export_req["scope"] = "read_only"
        export_res = run(export_req, adapter, live=True)
        self.assertEqual(export_res["outcome"], "passed")

        read_res = run(
            {
                "schema": 1,
                "mode": "import",
                "workspace_id": "ws-live-read",
                "archive_name": "bundle.tar",
                "provided_inputs": {"app.apk": self.apk_digest},
                "run_id": "run-orig-99",
                "scope": "read_only",
            },
            adapter,
            live=True,
        )
        self.assertEqual(read_res["outcome"], "failed")
        self.assertEqual(read_res["reason"], "reused_source_run_id")
        self.assertEqual(read_res["extracted"], [])


if __name__ == "__main__":
    unittest.main()
