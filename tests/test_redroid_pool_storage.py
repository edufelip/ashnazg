"""Private, host-only storage acceptance for the ReDroid pool.

These tests intentionally use temporary directories and process fakes.  They
exercise the file and state contracts without Docker, ADB, Binderfs, or a
device.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from scripts.redroid_pool import (
    CloneEngine,
    PoolError,
    PressureMonitor,
    RedroidPool,
    Replenisher,
    _tree_digest,
    artifact_key,
)


class StorageSupervisor:
    def __init__(self, spec, events, *, fail=False, foreign=False):
        self.spec = spec
        self.events = events
        self.fail = fail
        self.foreign = foreign

    def run(self):
        self.events.append(("ready", self.spec.slot_id, self.spec.mode))
        if self.spec.slot_id != "template" and self.spec.mode == "fresh":
            (self.spec.data_root / "package-marker").write_bytes(b"fresh-package")
            (self.spec.data_root / "user-marker").write_bytes(b"dirty-user")
        elif self.spec.slot_id != "template":
            (self.spec.data_root / "package-marker").write_bytes(b"clean-package")
        if self.spec.slot_id == "template":
            (self.spec.data_root / "template-marker").write_bytes(b"template")
        if self.fail:
            raise RuntimeError("injected boot failure")
        return {"run_id": self.spec.run_id, "ready": True}

    def cleanup(self):
        self.events.append(("clean", self.spec.slot_id))

    def reset(self, *_):
        self.events.append(("reset", self.spec.slot_id))
        marker = self.spec.data_root / "user-marker"
        if marker.exists():
            marker.unlink()
        return True


class PoolStorageTests(unittest.TestCase):
    def grant(self, operation="acquire", **extra):
        value = {
            "operation": operation,
            "backend": "redroid",
            "consent": {
                "acquire": "lease_start",
                "release": "release",
                "reconnect": "same_owner_reconnect",
                "recover": "operator_recovery",
                "replenish": "background_replenish",
                "repair": "operator_repair",
                "shrink": "pressure_shrink",
                "template": "template_create",
            }.get(operation),
            "expires_at": time.time() + 60,
        }
        value.update(extra)
        return value

    def pool(self, root, events, *, size=1, factory=None, artifact=None,
             require_private_binder=True):
        def make(spec):
            return (factory or StorageSupervisor)(spec, events)

        return RedroidPool(root, size=size, supervisor_factory=make,
                           grant_verifier=lambda value: True, artifact=artifact,
                           require_private_binder=require_private_binder)

    def test_real_fallback_reports_measured_files_and_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "template"
            source.mkdir(mode=0o700)
            (source / "a.bin").write_bytes(b"a" * 17)
            nested = source / "nested"
            nested.mkdir(mode=0o700)
            (nested / "b.bin").write_bytes(b"b" * 29)
            destination = root / "slot"

            result = CloneEngine(root, reflink=lambda *_: False,
                                 snapshot=lambda *_: False).clone(source, destination)

            self.assertEqual(result.method, "copy")
            self.assertEqual(result.file_count, 2)
            self.assertEqual(result.bytes_copied, 46)
            self.assertEqual(_tree_digest(source), _tree_digest(destination))
            self.assertEqual((destination / "nested/b.bin").read_bytes(), b"b" * 29)

    def test_sparse_source_is_rejected_before_any_destination_is_published(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "template"
            source.mkdir(mode=0o700)
            sparse = source / "sparse.bin"
            with sparse.open("wb") as stream:
                stream.seek(1 << 20)
                stream.write(b"x")
            with self.assertRaisesRegex(PoolError, "sparse"):
                CloneEngine(root, reflink=lambda *_: False).clone(source, root / "slot")
            self.assertFalse((root / "slot").exists())

    def test_injected_partial_copy_is_marked_and_pool_quarantines_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "template"
            source.mkdir(mode=0o700)
            (source / "one").write_bytes(b"one")
            (source / "two").write_bytes(b"two")
            destination = root / "slot-00" / "data"
            (root / "slot-00").mkdir(mode=0o700)

            def failing_copy(src, dst):
                dst.mkdir(mode=0o700)
                shutil.copy2(src / "one", dst / "one")
                raise OSError("injected copy failure")

            with self.assertRaises(PoolError):
                CloneEngine(root, reflink=lambda *_: False, copier=failing_copy).clone(source, destination)
            self.assertTrue((destination / ".clone-incomplete.json").is_file())

            events = []
            pool = self.pool(root, events)
            with pool._locked() as state:
                slot = state["slots"][0]
                run_id = str(uuid.uuid4())
                slot.update({"state": "booting", "run_id": run_id,
                             "container_name": f"ashnazg-redroid-{run_id}",
                             "session_id": "s", "owner_id": "o", "generation": 1})
                pool._write_state(state)
            grant = self.grant("recover", schema=1,
                               authority="ashnazg-lease-authority-v1", channel="inherited-pipe-v1",
                               worker_id="a" * 64, nonce="b" * 64,
                               session_id="s", owner_id="o", generation=1)
            result = pool.recover_stale("slot-00", grant)
            self.assertEqual(result["state"], "free")
            self.assertTrue(list((root / "quarantine").glob("released-*")))

    def test_mode_state_matrix_preserves_only_declared_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events)
            pool.create_template()

            fresh = pool.acquire("fresh", "owner", 1, "fresh", self.grant())
            fresh_data = Path(fresh["data_root"])
            self.assertTrue((fresh_data / "user-marker").exists())
            self.assertFalse((fresh_data / "template-marker").exists())

            restarted = pool.acquire("fresh", "owner", 1, "restart", self.grant())
            self.assertEqual(restarted["state"], "ready")
            self.assertTrue((fresh_data / "user-marker").exists())

            reset = pool.acquire("fresh", "owner", 1, "reset", self.grant())
            self.assertEqual(reset["mode"], "reset")
            self.assertFalse((fresh_data / "user-marker").exists())
            self.assertTrue((fresh_data / "package-marker").exists())

            pool.release("fresh", "owner", 1, self.grant("release"))
            clean = pool.acquire("clean", "owner", 1, "clean", self.grant())
            clean_data = Path(clean["data_root"])
            self.assertTrue((clean_data / "template-marker").exists())
            self.assertFalse((clean_data / "user-marker").exists())
            pool.release("clean", "owner", 1, self.grant("release"))

            fresh_again = pool.acquire("fresh-again", "owner", 1, "fresh", self.grant())
            fresh_again_data = Path(fresh_again["data_root"])
            self.assertFalse((fresh_again_data / "template-marker").exists())
            self.assertTrue((fresh_again_data / "user-marker").exists())
            self.assertEqual([event[0] for event in events].count("reset"), 1)

    def test_template_manifest_records_stopped_clean_identity_and_measurements(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events)

            document = pool.create_template(source_sha="source", app_sha="app")

            manifest = json.loads((root / "template" / "manifest.json").read_text())
            self.assertEqual(manifest["state"], "stopped-clean")
            self.assertEqual(manifest["profile"], "android15-64only")
            self.assertTrue(manifest["image_digest"].startswith("sha256:"))
            self.assertEqual(manifest["source_sha"], "source")
            self.assertEqual(manifest["app_sha256"], "app")
            self.assertEqual(manifest["data_root"], str(root / "template" / "data"))
            self.assertEqual(manifest["data_digest"], document["data_digest"])
            self.assertEqual(manifest["file_count"], 1)
            self.assertEqual(manifest["bytes"], len(b"template"))
            self.assertEqual(_tree_digest(root / "template" / "data")[1:], (1, len(b"template")))
            self.assertIn(("clean", "template"), events)

    def test_failed_template_replacement_preserves_previous_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events)
            first = pool.create_template(source_sha="old-source")
            previous = (root / "template/manifest.json").read_text()

            def fail(spec):
                return StorageSupervisor(spec, events, fail=True)

            pool.supervisor_factory = fail
            with self.assertRaises(PoolError):
                pool.create_template(source_sha="new-source")
            self.assertEqual((root / "template/manifest.json").read_text(), previous)
            self.assertEqual(pool.status()["template"]["digest"], first["data_digest"])
            self.assertTrue(list((root / "quarantine").glob("template-failed-*")))

    def test_changed_artifact_digest_invalidates_and_quarantines_old_bytes(self):
        artifact_a = {
            "app_sha": "a" * 64, "package": "com.example.app", "version_code": 1,
            "assets": [("asset.bin", "b" * 64)], "profile": "android15-64only",
            "image_digest": "sha256:" + "c" * 64, "source_sha": "d" * 40,
        }
        artifact_b = dict(artifact_a, assets=[("asset.bin", "e" * 64)])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            first = self.pool(root, events, artifact=artifact_a)
            result = first.acquire("s", "o", 1, "fresh", self.grant())
            old_key = result["cache_key"]
            old_data = Path(result["data_root"])
            (old_data / "old-cache-byte").write_bytes(b"old")

            second = self.pool(root, events, artifact=artifact_b)
            new_key = second._configured_cache_key
            self.assertNotEqual(old_key, new_key)
            self.assertEqual(second.invalidate_cache(new_key), ["slot-00"])
            self.assertEqual(second.status()["slots"][0]["state"], "ready")
            self.assertEqual(second.status()["slots"][0]["stale_cache_key"], new_key)
            second.release("s", "o", 1, self.grant("release"))
            self.assertEqual(second.status()["slots"][0]["cache_key"], new_key)
            self.assertTrue(list((root / "quarantine").glob("released-*")))
            self.assertTrue(any((path / "old-cache-byte").is_file()
                                for path in (root / "quarantine").glob("released-*")))

    def test_replenisher_quarantines_a_failed_boot_without_touching_ready_work(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []

            def factory(spec, event_log):
                return StorageSupervisor(spec, event_log, fail=spec.slot_id == "slot-01")

            pool = self.pool(root, events, size=2, factory=factory,
                             require_private_binder=False)
            result = pool.acquire("already", "owner", 1, "fresh", self.grant())
            self.assertEqual(result["slot_id"], "slot-00")
            refill = pool  # The same fake process remains the authority-owned worker.
            from scripts.redroid_pool import Replenisher

            created = Replenisher(refill).replenish(
                2, session_id="already", owner_id="owner", generation=1,
                grant=self.grant("replenish"))
            self.assertEqual(created, [])
            status = pool.status()
            self.assertEqual(status["slots"][0]["state"], "ready")
            self.assertEqual(status["slots"][1]["state"], "quarantined")
            failed = status["slots"][1]["run_id"]
            receipt = root / "quarantine" / failed / "receipt.json"
            self.assertTrue(receipt.is_file())
            self.assertIn("injected boot failure", receipt.read_text())
            self.assertEqual([event for event in events if event == ("clean", "slot-00")], [])

    def test_replenisher_refuses_a_live_persistent_owner_without_mutating_slots(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pool = self.pool(root, [], require_private_binder=False)
            with pool._locked() as state:
                state["replenisher"] = {
                    "pid": os.getpid(),
                    "owner_start_identity": Replenisher._start_identity(os.getpid()),
                    "heartbeat": time.monotonic(),
                    "active": True,
                }
                pool._write_state(state)

            with self.assertRaisesRegex(PoolError, "already active"):
                Replenisher(pool).replenish(
                    1, session_id="s", owner_id="o", generation=1,
                    grant=self.grant("replenish"),
                )
            self.assertEqual(pool.status()["slots"][0]["state"], "free")
            state = json.loads((root / "pool.json").read_text(encoding="utf-8"))
            self.assertTrue(state["replenisher"]["active"])

    def test_replenisher_reclaims_a_dead_persistent_owner_before_refill(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pool = self.pool(root, [], require_private_binder=False)
            with pool._locked() as state:
                state["replenisher"] = {
                    "pid": 99999999,
                    "owner_start_identity": "stale-owner",
                    "heartbeat": 0.0,
                    "active": True,
                }
                pool._write_state(state)

            created = Replenisher(pool).replenish(
                1, session_id="s", owner_id="o", generation=1,
                grant=self.grant("replenish"),
            )
            self.assertEqual(len(created), 1)
            state = json.loads((root / "pool.json").read_text(encoding="utf-8"))
            self.assertFalse(state["replenisher"]["active"])
            self.assertEqual(state["replenisher"]["pid"], os.getpid())
            self.assertEqual(state["slots"][0]["state"], "ready")

    def test_replenisher_reclaims_dead_owner_slots_into_quarantine(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pool = self.pool(root, [], size=2, require_private_binder=False)
            # An interactive lease may legitimately share the refill's identity.
            leased = pool.acquire("refill", "worker", 1, "fresh", self.grant())
            self.assertEqual(leased["slot_id"], "slot-00")
            run_id = str(uuid.uuid4())
            with pool._locked() as state:
                slot = state["slots"][1]
                slot.update({"state": "ready", "run_id": run_id, "refill": True,
                             "container_name": f"ashnazg-redroid-{run_id}",
                             "session_id": "refill", "owner_id": "worker", "generation": 1})
                data = Path(slot["data_root"])
                data.mkdir(mode=0o700, parents=True)
                (data / "inflight").write_bytes(b"retain")
                state["replenisher"] = {
                    "pid": 99999999, "owner_start_identity": "stale-owner",
                    "heartbeat": 0.0, "active": True,
                    "session_id": "refill", "owner_id": "worker", "generation": 1,
                }
                pool._write_state(state)

            Replenisher(pool).replenish(
                0, session_id="next", owner_id="worker-next", generation=1,
                grant=self.grant("replenish"),
            )
            state = pool.status()
            self.assertEqual(state["slots"][0]["state"], "ready")
            self.assertEqual(state["slots"][0]["run_id"], leased["run_id"])
            self.assertEqual(state["slots"][1]["state"], "quarantined")
            self.assertTrue((data / "inflight").is_file())
            receipt = root / "quarantine" / run_id / "receipt.json"
            self.assertTrue(receipt.is_file())
            self.assertIn("replenisher owner exited", receipt.read_text(encoding="utf-8"))

    def test_replenisher_refuses_pid_reuse_identity_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pool = self.pool(root, [], require_private_binder=False)
            with pool._locked() as state:
                state["replenisher"] = {
                    "pid": os.getpid(), "owner_start_identity": "different-process",
                    "heartbeat": time.monotonic(), "active": True,
                }
                pool._write_state(state)

            with self.assertRaisesRegex(PoolError, "identity changed"):
                Replenisher(pool).replenish(
                    0, session_id="s", owner_id="o", generation=1,
                    grant=self.grant("replenish"),
                )
            state = json.loads((root / "pool.json").read_text(encoding="utf-8"))
            self.assertTrue(state["replenisher"]["active"])

    def test_replenisher_fills_free_slots_without_readopting_warm_ones(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []

            class WarmSupervisor(StorageSupervisor):
                def reconnect(self):
                    raise AssertionError("refill must not adopt an existing warm slot")

            pool = self.pool(root, events, size=2, factory=WarmSupervisor,
                             require_private_binder=False)
            created = Replenisher(pool).replenish(
                2, session_id="refill", owner_id="worker", generation=1,
                grant=self.grant("replenish"),
            )
            self.assertEqual([slot["slot_id"] for slot in created], ["slot-00", "slot-01"])
            self.assertEqual([slot["state"] for slot in pool.status()["slots"]], ["ready", "ready"])
            self.assertTrue(all(slot["session_id"] is None and "refill" not in slot
                                for slot in pool.status()["slots"]))

    def test_replenisher_publishes_unleased_warm_slot_for_next_owner(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []

            class WarmSupervisor(StorageSupervisor):
                def reconnect(self):
                    events.append(("reconnect", self.spec.slot_id))
                    return {"ready": True, "status": "ready", "run_id": self.spec.run_id,
                            "slot_id": self.spec.slot_id, "container_name": self.spec.container_name,
                            "adb_port": self.spec.adb_port}

            pool = self.pool(root, events, factory=WarmSupervisor, require_private_binder=False)
            Replenisher(pool).replenish(
                1, session_id="refill", owner_id="worker", generation=1,
                grant=self.grant("replenish"),
            )
            warm = pool.status()["slots"][0]
            self.assertEqual(warm["state"], "ready")
            self.assertIsNone(warm["session_id"])
            self.assertIsNone(warm["owner_id"])
            self.assertIsNone(warm["generation"])

            next_pool = self.pool(root, events, factory=WarmSupervisor, require_private_binder=False)
            result = next_pool.acquire("session", "owner", 1, "clean", self.grant())
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["session_id"], "session")
            self.assertEqual([event[0] for event in events], ["ready", "reconnect"])

    def test_repair_consumes_matching_quarantine_receipt_and_frees_slot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events, require_private_binder=False)
            run_id = str(uuid.uuid4())
            with pool._locked() as state:
                slot = state["slots"][0]
                slot.update({"state": "quarantined", "run_id": run_id,
                             "container_name": f"ashnazg-redroid-{run_id}",
                             "session_id": "stale-session", "owner_id": "stale-owner",
                             "generation": 3})
                pool._quarantine(slot, "injected repair fixture")
                pool._write_state(state)

            with self.assertRaisesRegex(PoolError, "does not match"):
                pool.repair(
                    "slot-00",
                    self.grant("repair", session_id="other", owner_id="stale-owner", generation=3),
                )
            self.assertEqual(pool.status()["slots"][0]["state"], "quarantined")

            result = pool.repair(
                "slot-00",
                self.grant("repair", session_id="stale-session", owner_id="stale-owner", generation=3),
            )

            self.assertEqual(result["state"], "free")
            self.assertEqual(events, [("clean", "slot-00")])
            self.assertTrue((root / "quarantine" / run_id / "receipt.json").is_file())

    def test_recovery_and_pressure_shrink_keep_foreign_or_active_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events, size=3, require_private_binder=False)
            now = [100.0]
            with pool._locked() as state:
                for index, slot in enumerate(state["slots"]):
                    run_id = str(uuid.uuid4())
                    slot.update({"state": "ready", "run_id": run_id,
                                 "container_name": f"ashnazg-redroid-{run_id}",
                                 "session_id": None, "owner_id": None, "generation": None,
                                 "idle_since": now[0] - index,
                                 "data_root": str(root / slot["slot_id"] / "data")})
                    data = Path(slot["data_root"])
                    data.mkdir(mode=0o700, parents=True)
                    (data / f"slot-{index}").write_bytes(b"x")
                state["slots"][1].update({"state": "active", "session_id": "active",
                                           "owner_id": "owner", "generation": 1})
                state["slots"][2].update({"state": "booting", "session_id": "boot",
                                           "owner_id": "owner", "generation": 1})
                pool._write_state(state)

            result = pool.shrink_idle({"pressure": True}, min_ready=0)
            self.assertEqual(result["evicted"], ["slot-00"])
            status = pool.status()
            self.assertEqual(status["slots"][1]["state"], "active")
            self.assertEqual(status["slots"][2]["state"], "booting")
            self.assertTrue(list((root / "quarantine").glob("released-*")))

    def test_interrupted_reset_persists_recovery_state_and_releases_owned_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events)
            pool.acquire("session", "owner", 1, "fresh", self.grant())
            started = root / "reset-started"
            child_script = """
import sys
import time
from pathlib import Path
from scripts.redroid_pool import RedroidPool

class BlockingReset:
    def __init__(self, spec, started, release):
        self.spec = spec
        self.started = started
        self.release = release

    def reset(self, *_):
        self.started.write_text("started", encoding="utf-8")
        while not self.release.exists():
            time.sleep(0.01)
        return True

    def cleanup(self):
        return True

root, started, release = map(Path, sys.argv[1:])
pool = RedroidPool(
    root,
    supervisor_factory=lambda spec: BlockingReset(spec, started, release),
    grant_verifier=lambda value: True,
)
pool.acquire("session", "owner", 1, "reset", {
    "operation": "acquire", "backend": "redroid", "consent": "lease_start",
    "verified": True,
    "expires_at": time.time() + 60,
})
"""
            release = root / "reset-release"
            process = subprocess.Popen(
                [sys.executable, "-c", child_script, str(root), str(started), str(release)],
                cwd=Path(__file__).parents[1],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 5
                while not started.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(started.is_file(), "reset child did not enter the fault-injection barrier")
                state = json.loads((root / "pool.json").read_text(encoding="utf-8"))
                self.assertEqual(state["slots"][0]["state"], "resetting")
                recovery = self.pool(root, events)
                grant = self.grant(
                    "recover", schema=1, authority="ashnazg-lease-authority-v1",
                    channel="inherited-pipe-v1", worker_id="a" * 64, nonce="b" * 64,
                    session_id="session", owner_id="owner", generation=1,
                )
                with self.assertRaisesRegex(PoolError, "still active"):
                    recovery.recover_stale("slot-00", grant)
            finally:
                process.terminate()
                process.wait(timeout=5)

            recovery = self.pool(root, events)
            result = recovery.recover_stale("slot-00", grant)
            self.assertEqual(result["state"], "free")
            self.assertEqual(recovery.status()["slots"][0]["state"], "free")
            self.assertTrue(list((root / "quarantine").glob("released-*")))

    def test_pressure_sources_report_battery_boundary_and_unknown_data_fail_closed(self):
        monitor = PressureMonitor(memory_psi=lambda: None, memory_events=lambda: None,
                                  battery=lambda: {"status": "Discharging", "capacity": 20})
        sample = monitor.sample()
        self.assertEqual(sample["status"], "pressure")
        self.assertTrue(sample["battery_pressure"])

        malformed = PressureMonitor(memory_psi=lambda: None, memory_events=lambda: None,
                                    battery=lambda: {"status": "Discharging", "capacity": True})
        self.assertEqual(malformed.sample()["status"], "pressure_unknown")
        unavailable = PressureMonitor(memory_psi=lambda: None, memory_events=lambda: None,
                                      battery=lambda: {"status": "Unknown", "capacity": 20})
        self.assertEqual(unavailable.sample()["status"], "pressure_unknown")

    def test_unknown_pressure_preserves_warm_capacity_and_stopped_template(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = self.pool(root, events, require_private_binder=False)
            pool.create_template()
            Replenisher(pool).replenish(
                1, session_id="refill", owner_id="worker", generation=1,
                grant=self.grant("replenish"),
            )
            result = pool.shrink_idle({"pressure": None}, min_ready=0)
            self.assertEqual(result, {"status": "pressure_unknown", "evicted": []})
            self.assertEqual(pool.status()["slots"][0]["state"], "ready")
            self.assertTrue((root / "template" / "manifest.json").is_file())

    def test_pressure_monitor_reads_nested_cgroup_events_not_unrelated_root_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cgroup = root / "cgroup"
            nested = cgroup / "user.slice" / "worker.scope"
            nested.mkdir(parents=True)
            (cgroup / "memory.events").write_text("oom 99\noom_kill 99\n", encoding="utf-8")
            events = nested / "memory.events"
            events.write_text("oom 0\noom_kill 0\n", encoding="utf-8")
            proc_cgroup = root / "self.cgroup"
            proc_cgroup.write_text("0::/user.slice/worker.scope\n", encoding="utf-8")

            monitor = PressureMonitor(
                memory_psi=lambda: None,
                battery=lambda: None,
                proc_cgroup_path=proc_cgroup,
                cgroup_mount=cgroup,
            )
            self.assertEqual(monitor.events_path, events)
            self.assertEqual(monitor.sample()["status"], "normal")

            events.write_text("oom 1\noom_kill 0\n", encoding="utf-8")
            sample = monitor.sample()
            self.assertEqual(sample["status"], "pressure")
            self.assertEqual(sample["reasons"], ["cgroup_oom"])

    def test_pressure_monitor_missing_nested_events_does_not_use_unrelated_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cgroup = root / "cgroup"
            (cgroup / "user.slice" / "worker.scope").mkdir(parents=True)
            (cgroup / "memory.events").write_text("oom 0\noom_kill 0\n", encoding="utf-8")
            proc_cgroup = root / "self.cgroup"
            proc_cgroup.write_text("0::/user.slice/worker.scope\n", encoding="utf-8")

            monitor = PressureMonitor(
                memory_psi=lambda: None,
                battery=lambda: None,
                proc_cgroup_path=proc_cgroup,
                cgroup_mount=cgroup,
            )
            sample = monitor.sample()
            self.assertEqual(sample["status"], "pressure_unknown")
            self.assertIsNone(sample["pressure"])

    def test_pressure_monitor_default_host_preflight_is_read_only(self):
        monitor = PressureMonitor()
        sample = monitor.sample()
        self.assertIn(sample["status"], {"normal", "pressure", "pressure_unknown"})
        if monitor.events_path is not None:
            self.assertTrue(monitor.events_path.is_file())

    def test_status_subprocess_uses_rust_forwarding_argument_order(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            RedroidPool(root, supervisor_factory=lambda spec: StorageSupervisor(spec, []),
                        grant_verifier=lambda value: True)
            command = [sys.executable, "scripts/redroid_pool.py", "--state-dir", str(root),
                       "--size", "1", "--profile", "android15-64only", "status"]
            process = subprocess.run(command, cwd=Path(__file__).parents[1],
                                     check=False, capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stderr)
            state = json.loads(process.stdout)
            self.assertEqual(state["schema"], 1)
            self.assertEqual(state["slots"][0]["state"], "free")


if __name__ == "__main__":
    unittest.main()
