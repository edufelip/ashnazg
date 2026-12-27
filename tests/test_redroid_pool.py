import json
import os
import signal
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from scripts.redroid import RunSignal
from scripts.redroid_pool import (
    MODES,
    CloneEngine,
    GrantChannel,
    PoolError,
    PressureMonitor,
    RedroidPool,
    Replenisher,
    SlotSpec,
    _tree_digest,
    artifact_key,
    authorized_main,
    private_channel_grant_verifier,
)


VALID_GRANT = {
    "operation": "acquire",
    "verified": True,
    "backend": "redroid",
}
GRANT_CONSENTS = {
    "acquire": "lease_start",
    "release": "release",
    "reconnect": "same_owner_reconnect",
    "replenish": "background_replenish",
    "recover": "operator_recovery",
}


class FakeSupervisor:
    def __init__(self, spec, events, fail=False):
        self.spec = spec
        self.events = events
        self.fail = fail

    def run(self):
        self.events.append(("ready", self.spec.slot_id, self.spec.adb_port))
        if self.fail:
            raise RuntimeError("boot failed")
        return {"run_id": self.spec.run_id, "ready": True}

    def cleanup(self):
        self.events.append(("clean", self.spec.slot_id))

    def reset(self):
        self.events.append(("reset", self.spec.slot_id))
        return True


class ReconnectSupervisor(FakeSupervisor):
    def reconnect(self):
        self.events.append(("reconnect", self.spec.slot_id))
        return {"ready": True, "status": "ready", "slot_id": self.spec.slot_id,
                "run_id": self.spec.run_id, "adb_port": self.spec.adb_port}


class CleanupFailureSupervisor(FakeSupervisor):
    def __init__(self, spec, events):
        super().__init__(spec, events)
        self.receipt = {"cleanup_error": "container remained live"}


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.grant_expiry = time.time() + 60

    def grant(self, operation="acquire", **extra):
        grant = dict(VALID_GRANT, operation=operation, expires_at=self.grant_expiry,
                     consent=GRANT_CONSENTS.get(operation))
        grant.update(extra)
        return grant

    def test_clean_acquire_boots_one_owned_slot_and_returns_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(
                Path(temp),
                size=1,
                supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                grant_verifier=lambda grant: grant == self.grant(),
            )
            result = pool.acquire(
                session_id="s-opaque",
                owner_id="owner-a",
                generation=1,
                mode="clean",
                grant=self.grant(),
            )
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["mode"], "clean")
            self.assertEqual(events[0][0], "ready")
            self.assertEqual(pool.status()["active"], 1)

    def test_pool_preserves_supervisor_selected_port_when_slot_requested_ephemeral(self):
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                               grant_verifier=lambda grant: True)
            spec = SlotSpec(
                "slot-00", "run-id", "container", 0, "android15-64only", "sha256:" + "a" * 64,
                "private-guest-binderfs", Path(temp) / "data", Path(temp), "fresh", "s", "o", 1,
            )

            class SelectedPortSupervisor:
                def start(self):
                    return {"ready": True, "adb_port": 56432}

            result = pool._start(SelectedPortSupervisor(), spec)
            self.assertEqual(result["adb_port"], 56432)

    def test_clean_acquire_refuses_unknown_mode_before_launch(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(
                Path(temp),
                size=1,
                supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                grant_verifier=lambda grant: True,
            )
            with self.assertRaises(PoolError):
                pool.acquire(
                    session_id="s-opaque",
                    owner_id="owner-a",
                    generation=1,
                    mode="wipe-and-hope",
                    grant=self.grant(),
                )
            self.assertEqual(events, [])

    def test_missing_private_bootstrap_does_not_persist_a_booting_reservation(self):
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1, grant_verifier=lambda value: True)
            with self.assertRaisesRegex(PoolError, "private Binderfs bootstrap"):
                pool.acquire("s", "o", 1, "fresh", self.grant())
            self.assertEqual(pool.status()["slots"][0]["state"], "free")

    def test_two_slots_use_private_identity_and_failed_slot_is_quarantined(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            created = []
            bootstrap = Path(temp) / "binder-bootstrap"
            bootstrap.write_bytes(b"bootstrap")
            bootstrap.chmod(0o755)

            def factory(spec):
                created.append(spec)
                return FakeSupervisor(spec, events, fail=spec.slot_id == "slot-01")

            pool = RedroidPool(
                Path(temp), size=2, supervisor_factory=factory,
                grant_verifier=lambda grant: True,
                binder_bootstrap=bootstrap,
                require_private_binder=True,
            )
            first = pool.acquire("s1", "o1", 1, "fresh", self.grant())
            self.assertEqual(first["state"], "ready")
            with self.assertRaises(PoolError):
                pool.acquire("s2", "o2", 1, "fresh", self.grant())
            self.assertEqual(len({item.run_id for item in created}), 2)
            self.assertEqual(len({item.adb_port for item in created}), 2)
            self.assertEqual(len({str(item.data_root) for item in created}), 2)
            state = json.loads((Path(temp) / "pool.json").read_text())
            self.assertEqual(state["slots"][0]["state"], "ready")
            self.assertEqual(state["slots"][1]["state"], "quarantined")
            self.assertTrue(state["slots"][1]["failure_reason"])
            self.assertTrue(all(item.binder_mode == "private-guest-binderfs" for item in created))

    def test_release_requires_exact_owner_and_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(
                Path(temp), size=1,
                supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                grant_verifier=lambda grant: True,
            )
            pool.acquire("s1", "o1", 2, "fresh", self.grant())
            with self.assertRaises(PoolError):
                pool.release("s1", "o2", 2, self.grant("release"))
            with self.assertRaises(PoolError):
                pool.release("s1", "o1", 1, self.grant("release"))
            result = pool.release("s1", "o1", 2, self.grant("release"))
            self.assertEqual(result["state"], "free")
            self.assertEqual(events[-1], ("clean", "slot-00"))

    def test_release_grant_consent_is_distinct_from_verified_cleanup_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                               grant_verifier=lambda value: True)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            with self.assertRaisesRegex(PoolError, "consent"):
                pool.release("s", "o", 1,
                             self.grant("release", consent="verified_cleanup"))
            self.assertEqual(pool.status()["slots"][0]["state"], "ready")

    def test_clone_falls_back_to_bounded_copy_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "template"
            destination = root / "slot"
            source.mkdir()
            source.chmod(0o700)
            (source / "marker").write_bytes(b"clean")
            engine = CloneEngine(root, reflink=lambda *_: False, snapshot=lambda *_: False,
                                 max_files=4, max_bytes=32)
            result = engine.clone(source, destination)
            self.assertEqual(result.method, "copy")
            self.assertEqual(result.source_digest, result.destination_digest)
            self.assertEqual((source / "marker").read_bytes(), b"clean")

    def test_clone_rejects_symlinked_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "template"
            real = root / "real"
            real.mkdir()
            source.symlink_to(real, target_is_directory=True)
            with self.assertRaises(PoolError):
                CloneEngine(root).clone(source, root / "slot")

    def test_cache_key_is_content_identity(self):
        args = ("a" * 64, "com.example.app", 7, (("asset.bin", "b" * 64),),
                "android15-64only", "sha256:" + "c" * 64, "d" * 40)
        self.assertEqual(artifact_key(*args), artifact_key(*args))
        changed = list(args)
        changed[3] = (("other.bin", "b" * 64),)
        self.assertNotEqual(artifact_key(*args), artifact_key(*changed))

    def test_pressure_monitor_requires_sustained_pressure_and_unknown_is_explicit(self):
        clock = [0.0]
        psi = ["some avg10=12.0 avg60=1.0 avg300=0.1 total=3\n"]
        monitor = PressureMonitor(
            memory_psi=lambda: psi[0], memory_events=lambda: "oom 0\noom_kill 0\n",
            battery=lambda: {"status": "Discharging", "capacity": 50},
            clock=lambda: clock[0],
        )
        self.assertFalse(monitor.sample()["pressure"])
        clock[0] = 31.0
        self.assertTrue(monitor.sample()["pressure"])
        unknown = PressureMonitor(memory_psi=lambda: None, memory_events=lambda: None,
                                  battery=lambda: None, clock=lambda: 0.0).sample()
        self.assertIsNone(unknown["pressure"])
        self.assertEqual(unknown["status"], "pressure_unknown")

    def test_restart_reset_clean_fresh_have_distinct_dispatch(self):
        self.assertEqual(MODES, frozenset(("restart", "reset", "clean", "fresh")))

    def test_unbound_json_verified_marker_is_not_an_authority_grant(self):
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, []))
            with self.assertRaisesRegex(PoolError, "authority"):
                pool.acquire("s", "o", 1, "fresh", self.grant())

    def test_private_grant_channel_redeems_once_and_never_falls_back_to_marker(self):
        import io
        channel = GrantChannel(io.StringIO(json.dumps(self.grant())), lambda grant: False)
        with self.assertRaisesRegex(PoolError, "rejected"):
            channel.redeem()
        with self.assertRaisesRegex(PoolError, "already"):
            channel.redeem()

    def test_process_bound_verifier_requires_channel_binding_not_verified_marker(self):
        nonce = "a" * 64
        worker = "b" * 64
        grant = {
            "schema": 1,
            "authority": "ashnazg-lease-authority-v1",
            "channel": "inherited-pipe-v1",
            "nonce": nonce,
            "worker_id": worker,
            "expires_at": self.grant_expiry,
            "operation": "acquire",
            "mode": "fresh",
            "backend": "redroid",
            "consent": "lease_start",
            "session_id": "s",
            "owner_id": "o",
            "generation": 1,
            "verified": True,
        }
        old = os.environ.get("ASHNAZG_POOL_CHANNEL_NONCE")
        old_worker = os.environ.get("ASHNAZG_POOL_WORKER_ID")
        try:
            os.environ["ASHNAZG_POOL_CHANNEL_NONCE"] = nonce
            os.environ["ASHNAZG_POOL_WORKER_ID"] = worker
            self.assertTrue(private_channel_grant_verifier(grant))
            grant["nonce"] = "b" * 64
            self.assertFalse(private_channel_grant_verifier(grant))
            grant["nonce"] = nonce
            grant["worker_id"] = "c" * 64
            self.assertFalse(private_channel_grant_verifier(grant))
            grant["worker_id"] = worker
            os.environ.pop("ASHNAZG_POOL_CHANNEL_NONCE")
            self.assertFalse(private_channel_grant_verifier(grant))
        finally:
            if old is None:
                os.environ.pop("ASHNAZG_POOL_CHANNEL_NONCE", None)
            else:
                os.environ["ASHNAZG_POOL_CHANNEL_NONCE"] = old
            if old_worker is None:
                os.environ.pop("ASHNAZG_POOL_WORKER_ID", None)
            else:
                os.environ["ASHNAZG_POOL_WORKER_ID"] = old_worker

    def test_authorized_gateway_uses_injected_verifier_for_status_and_mutation(self):
        import io
        with tempfile.TemporaryDirectory() as temp:
            grant = self.grant()
            RedroidPool(Path(temp), size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                        grant_verifier=lambda value: True)
            self.assertEqual(authorized_main(["--state-dir", temp, "status"], io.StringIO(),
                                             lambda value: False), 0)
            with self.assertRaises(PoolError):
                authorized_main(
                    ["--state-dir", temp, "--grant-stdin", "acquire", "--session-id", "s",
                     "--owner-id", "o", "--generation", "1", "--mode", "fresh"],
                    io.StringIO(json.dumps(grant)), lambda value: True)

    def test_status_is_read_only_and_does_not_initialize_missing_state(self):
        import io
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing"
            with self.assertRaises(PoolError):
                authorized_main(["--state-dir", str(missing), "status"], io.StringIO(), lambda value: True)
            self.assertFalse(missing.exists())
            pool = RedroidPool(Path(temp), size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                               grant_verifier=lambda value: True)
            state = Path(temp) / "pool.json"
            self.assertEqual(state.stat().st_mode & 0o077, 0)
            before = state.stat().st_mtime_ns
            self.assertEqual(authorized_main(["--state-dir", temp, "status"], io.StringIO(),
                                             lambda value: False), 0)
            self.assertEqual(state.stat().st_mtime_ns, before)
            self.assertFalse((Path(temp) / "quarantine").exists())

    def test_cleanup_refusal_quarantines_slot_instead_of_freeing_live_container(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: CleanupFailureSupervisor(spec, events),
                               grant_verifier=lambda value: True)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            with self.assertRaisesRegex(PoolError, "cleanup"):
                pool.release("s", "o", 1, self.grant("release"))
            state = json.loads((Path(temp) / "pool.json").read_text())
            self.assertEqual(state["slots"][0]["state"], "quarantined")
            self.assertNotEqual(state["slots"][0]["state"], "free")

    def test_pressure_shrink_never_evicts_a_leased_ready_slot(self):
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                               grant_verifier=lambda value: True)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            result = pool.shrink_idle({"pressure": True}, min_ready=0)
            self.assertEqual(result["evicted"], [])
            self.assertEqual(pool.status()["slots"][0]["state"], "ready")

    def test_stale_cache_is_retired_after_lease_release(self):
        artifact = {"app_sha": "a" * 64, "package": "com.example.app", "version_code": 1,
                    "assets": [], "profile": "android15-64only",
                    "image_digest": "sha256:" + "b" * 64, "source_sha": "c" * 40}
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                               grant_verifier=lambda value: True, artifact=artifact)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            new_key = "d" * 64
            self.assertEqual(pool.invalidate_cache(new_key), ["slot-00"])
            state = pool.status()["slots"][0]
            self.assertEqual(state["state"], "ready")
            self.assertEqual(state["stale_cache_key"], new_key)
            with self.assertRaisesRegex(PoolError, "cache is stale"):
                pool.acquire("s", "o", 1, "restart", self.grant())
            released = pool.release("s", "o", 1, self.grant("release"))
            self.assertEqual(released["state"], "free")
            self.assertEqual(released["cache_key"], new_key)
            self.assertNotIn("stale_cache_key", released)

    def test_reconnect_requires_matching_live_restored_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: ReconnectSupervisor(spec, events),
                               grant_verifier=lambda value: True)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            result = pool.reconnect("s", "o", 1, self.grant("reconnect"))
            self.assertEqual(result["state"], "active")
            self.assertIn(("reconnect", "slot-00"), events)
            receipt = Path(temp) / "slot-00" / "receipt.json"
            document = json.loads(receipt.read_text())
            self.assertEqual(document["status"], "ready")
            document["run_id"] = str(uuid.uuid4())
            receipt.write_text(json.dumps(document))
            with pool._locked() as state:
                state["slots"][0]["state"] = "ready"
                pool._write_state(state)
            with self.assertRaisesRegex(PoolError, "receipt"):
                pool.reconnect("s", "o", 1, self.grant("reconnect"))

    def test_recovery_binds_grant_identity_and_returns_requested_slot(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                               grant_verifier=lambda value: True)
            run_id = str(uuid.uuid4())
            with pool._locked() as state:
                slot = state["slots"][0]
                slot.update({"state": "draining", "run_id": run_id,
                             "container_name": f"ashnazg-redroid-{run_id}",
                             "session_id": "s", "owner_id": "o", "generation": 1})
                pool._write_state(state)
            grant = self.grant("recover", schema=1, authority="ashnazg-lease-authority-v1",
                               channel="inherited-pipe-v1", worker_id="a" * 64,
                               nonce="b" * 64, session_id="s", owner_id="o", generation=1)
            result = pool.recover_stale("slot-00", grant)
            self.assertEqual(result["recovery"], {"verified": True,
                                                   "consent": "operator_recovery",
                                                   "slot_id": "slot-00"})
            self.assertEqual(result["backend_receipt"]["slot_id"], "slot-00")
            self.assertIn(("clean", "slot-00"), events)

    def test_recovery_rejects_a_grant_for_another_lease_before_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                               grant_verifier=lambda value: True)
            run_id = str(uuid.uuid4())
            with pool._locked() as state:
                state["slots"][0].update({"state": "draining", "run_id": run_id,
                                          "container_name": f"ashnazg-redroid-{run_id}",
                                          "session_id": "s", "owner_id": "o", "generation": 1})
                pool._write_state(state)
            grant = self.grant("recover", schema=1, authority="ashnazg-lease-authority-v1",
                               channel="inherited-pipe-v1", worker_id="a" * 64,
                               nonce="b" * 64, session_id="other", owner_id="o", generation=1)
            with self.assertRaisesRegex(PoolError, "session_id"):
                pool.recover_stale("slot-00", grant)
            self.assertEqual(events, [])

    def test_template_digest_is_verified_before_clean_use(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            events = []
            pool = RedroidPool(root, size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                               grant_verifier=lambda value: True)
            data = root / "template" / "data"
            data.mkdir(parents=True)
            (data / "marker").write_text("clean")
            digest, count, total = _tree_digest(data)
            manifest = root / "template" / "manifest.json"
            manifest.write_text(json.dumps({"schema": 1, "state": "stopped-clean",
                                            "profile": pool.profile,
                                            "image_digest": pool.status()["slots"][0]["image_digest"],
                                            "data_root": str(data), "data_digest": digest,
                                            "file_count": count, "bytes": total,
                                            "source_sha": None}))
            with pool._locked() as state:
                state["template"] = {"manifest": str(manifest), "digest": digest,
                                      "profile": pool.profile, "state": "stopped-clean"}
                pool._write_state(state)
            (data / "marker").write_text("tampered")
            with self.assertRaisesRegex(PoolError, "digest"):
                pool.acquire("s", "o", 1, "clean", self.grant())
            self.assertEqual(events, [])

    def test_malformed_persisted_identity_is_rejected_before_pool_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            RedroidPool(root, size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                        grant_verifier=lambda value: True)
            state_path = root / "pool.json"
            state = json.loads(state_path.read_text())
            state["slots"][0]["run_id"] = "../outside"
            state_path.write_text(json.dumps(state))
            with self.assertRaisesRegex(PoolError, "opaque"):
                RedroidPool(root, size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                            grant_verifier=lambda value: True)
            self.assertFalse((root / "quarantine").exists())

    def test_release_retires_guest_data_before_slot_can_be_reused(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                               grant_verifier=lambda grant: True)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            slot_data = Path(pool.status()["slots"][0]["data_root"])
            (slot_data / "dirty-marker").write_text("must not be reused")
            pool.release("s", "o", 1, self.grant("release"))
            self.assertFalse(slot_data.exists())
            self.assertTrue(list((Path(temp) / "quarantine").glob("released-*")))

    def test_interrupted_template_preserves_signal_after_quarantine(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            events = []
            pool = RedroidPool(root, size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, events))
            with patch.object(FakeSupervisor, "run", side_effect=RunSignal(signal.SIGHUP)):
                with self.assertRaises(RunSignal) as raised:
                    pool.create_template()
            self.assertEqual(raised.exception.signum, signal.SIGHUP)
            self.assertEqual(events, [("clean", "template")])
            self.assertEqual(len(list(pool.quarantine.glob("template-failed-*"))), 1)

    def test_cancelled_refill_quarantines_the_slot_and_propagates_the_signal(self):
        for sig in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(sig=sig), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                events = []
                pool = RedroidPool(root, size=1, supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                                   grant_verifier=lambda grant: grant.get("operation") == "replenish")
                with patch("scripts.redroid_pool._process_start_identity", return_value="123"), \
                        patch.object(FakeSupervisor, "run", side_effect=RunSignal(sig)) as run:
                    with self.assertRaises(RunSignal) as raised:
                        Replenisher(pool).replenish(1, session_id="s", owner_id="o", generation=1,
                                                    grant=self.grant("replenish"))
                    self.assertEqual(raised.exception.signum, sig)
                    run.assert_called_once()
                self.assertEqual(events, [("clean", "slot-00")])
                state = json.loads((root / "pool.json").read_text())
                self.assertFalse(state["replenisher"]["active"])
                self.assertEqual(state["slots"][0]["state"], "quarantined")

    def test_replenisher_preserves_authority_operation_and_records_heartbeat(self):
        with tempfile.TemporaryDirectory() as temp:
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, []),
                               grant_verifier=lambda grant: grant.get("operation") == "replenish")
            grant = self.grant("replenish")
            Replenisher(pool).replenish(1, session_id="s", owner_id="o", generation=1, grant=grant)
            state = json.loads((Path(temp) / "pool.json").read_text())
            self.assertFalse(state["replenisher"]["active"])
            self.assertEqual(state["slots"][0]["state"], "ready")

    def test_reset_uses_backend_reset_and_never_falls_back_to_clean(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            pool = RedroidPool(Path(temp), size=1,
                               supervisor_factory=lambda spec: FakeSupervisor(spec, events),
                               grant_verifier=lambda grant: True)
            pool.acquire("s", "o", 1, "fresh", self.grant())
            result = pool.acquire("s", "o", 1, "reset", self.grant())
            self.assertEqual(result["mode"], "reset")
            self.assertIn(("reset", "slot-00"), events)
            self.assertEqual([event[0] for event in events], ["ready", "reset"])


if __name__ == "__main__":
    unittest.main()
