"""Pool transitions driven through the real supervisor and a scripted Docker/ADB.

The other pool tests inject whole fake supervisors, so they cannot see a
disagreement between the pool and ``RedroidSupervisor`` itself.
"""

import fcntl
import functools
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from scripts import redroid, redroid_pool
from scripts.redroid_pool import PoolError, PressureMonitor, RedroidPool, _tree_digest


class ScriptedHost:
    """Enough of Docker and ADB to boot, inspect, probe and remove containers."""

    def __init__(self):
        self.containers = {}
        self.shell = []
        self.failing_shell = ()
        self.docker_down = False
        self.boot_fails = False
        self.launch_hangs = False
        self.late = {}
        self.sources = {}

    def __call__(self, args, **_kwargs):
        result = redroid.CommandResult
        if args[0] == "adb":
            if args[1:2] != ["-s"]:
                return result(0)
            # adb joins the words after `shell`; the guest sees one string.
            command = " ".join(args[4:])
            self.shell.append(command)
            if command.startswith("sh -c "):
                # The guest shell would run only the first word of the command.
                command = command.split()[2]
            if any(marker in command for marker in self.failing_shell) or command == "test":
                return result(1)
            return result(0, "Success\n" if command.startswith("pm clear") else "")
        if self.docker_down:
            return result(1, "", "Cannot connect to the Docker daemon")
        pinned = redroid.IMAGE_PROFILES["android15-64only"]["index"]
        if args[1:] == ["image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", f"redroid/redroid@{pinned}"]:
            return result(0, "linux/amd64\n")
        if args[1] == "context":
            return result(0, "unix:///var/run/docker.sock")
        if args[1] == "run":
            name = args[args.index("--name") + 1]
            labels = dict(args[i + 1].split("=", 1) for i, word in enumerate(args) if word == "--label")
            self.containers[name] = labels
            data = next(word for word in args if word.endswith("target=/data"))
            source = Path(data.split("source=", 1)[1].split(",target=", 1)[0])
            self.sources[name] = str(source)
            if self.launch_hangs:
                self.late, self.containers = {name: labels}, {}
                raise redroid.subprocess.TimeoutExpired(args, 1)
            (source / "guest-marker").write_text("guest", encoding="utf-8")
            return result(0, "a" * 64)
        if args[1] == "ps":
            source = args[-1].removeprefix("volume=")
            self.ids = {hashlib.sha256(name.encode()).hexdigest(): name
                        for name in self.containers if self.sources[name] == source}
            return result(0, "\n".join(self.ids))
        if args[1] == "inspect" and args[-1] in getattr(self, "ids", {}):
            name = self.ids[args[-1]]
            return result(0, json.dumps([{
                "Id": args[-1], "Config": {"Labels": self.containers[name]},
                "Mounts": [{"Type": "bind", "Source": self.sources[name], "Destination": "/data"}]}]))
        if args[1] == "inspect":
            labels = self.containers.get(args[-1])
            if labels is None:
                return result(1, "\n", f"Error: No such object: {args[-1]}")
            return result(0, "|".join(labels.get(f"org.ashnazg.redroid.{name}", "")
                                      for name in ("run-id", "slot-id")))
        if args[1] == "rm":
            name = getattr(self, "ids", {}).get(args[-1], args[-1])
            return result(0 if self.containers.pop(name, None) else 1)
        return result(0)


class PoolSupervisorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "pool"
        self.root.mkdir(mode=0o700)
        self.bootstrap = self.root.parent / "binder-bootstrap"
        self.bootstrap.write_bytes(b"bootstrap")
        self.bootstrap.chmod(0o755)
        self.host = host = ScriptedHost()
        # A direct subprocess (such as a streamed pull) must never reach the host Docker.
        self.docker = str(self.root.parent / "unscripted-docker")

        def wait_ready(supervisor):
            supervisor.adb_connected = True
            if host.boot_fails:
                raise redroid.RedroidError("Android did not boot")

        for target, name, value in (
                (redroid, "validate_host", lambda *_: "amd64"),
                (redroid, "verify_image_index", lambda *_args, **_kwargs: "sha256:" + "d" * 64),
                (redroid.RedroidSupervisor, "_wait_ready", wait_ready),
                (redroid_pool, "RedroidSupervisor", functools.partial(
                    redroid.RedroidSupervisor, runner=self.host, docker_path=self.docker, adb_path="adb"))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def pool(self):
        return RedroidPool(self.root, binder_bootstrap=self.bootstrap, grant_verifier=lambda _: True,
                           app_package="com.example.app")

    @staticmethod
    def grant(operation, **extra):
        return {"operation": operation, "backend": "redroid", "expires_at": time.time() + 60,
                "consent": redroid_pool.GRANT_CONSENTS[operation], **extra}

    def lease_grant(self, operation):
        return self.grant(operation, session_id="s", owner_id="o", generation=1, schema=1,
                          authority="ashnazg-lease-authority-v1", channel="inherited-pipe-v1",
                          worker_id="a" * 64, nonce="b" * 64)

    def acquire(self, mode):
        return self.pool().acquire("s", "o", 1, mode, self.grant("acquire"))

    def slot(self):
        return self.pool().status()["slots"][0]

    def template(self):
        return self.pool().create_template(grant=self.grant("template"), app_sha="a" * 64, source_sha="b" * 40)

    def test_a_template_is_created_then_served_reset_and_released(self):
        # A stock image has no Ashnazg packages; that alone must not refuse it.
        self.host.failing_shell = ("dev.ashnazg.agent", "dev.ashnazg.fixture")
        self.template()
        self.assertEqual(self.host.containers, {})
        self.assertEqual(self.acquire("clean")["state"], "ready")
        self.assertEqual((self.root / "slot-00/data/guest-marker").read_text(), "guest")
        self.assertIn("test -c /dev/binder && test -c /dev/hwbinder && test -c /dev/vndbinder", self.host.shell)

        self.assertEqual(self.acquire("reset")["state"], "ready")
        self.assertEqual(self.host.shell[-1], "pm clear com.example.app")

        released = self.pool().release("s", "o", 1, self.grant("release"))
        self.assertEqual(released["state"], "free")
        self.assertEqual(self.host.containers, {})

    def test_one_process_can_boot_a_slot_again_after_releasing_it(self):
        pool = self.pool()
        for _ in range(2):
            pool.acquire("s", "o", 1, "fresh", self.grant("acquire"))
            pool.release("s", "o", 1, self.grant("release"))
        self.assertEqual(self.slot()["state"], "free")

    def test_reset_never_clears_an_app_in_a_foreign_container(self):
        self.acquire("fresh")
        next(iter(self.host.containers.values()))["org.ashnazg.redroid.run-id"] = "someone-else"
        with self.assertRaisesRegex(PoolError, "ownership"):
            self.acquire("reset")
        self.assertFalse(any(command.startswith("pm clear") for command in self.host.shell))

    def test_a_guest_without_binder_is_not_published(self):
        self.host.failing_shell = ("/dev/binder",)
        with self.assertRaisesRegex(PoolError, "capability_lost.*binder"):
            self.acquire("fresh")
        self.assertEqual(self.host.containers, {})
        self.assertEqual(self.slot()["state"], "quarantined")

    def test_a_failed_boot_that_cleaned_up_can_be_repaired(self):
        self.host.boot_fails = True
        with self.assertRaisesRegex(PoolError, "^Android did not boot$"):
            self.acquire("fresh")
        self.assertEqual(self.host.containers, {})
        # An unreachable daemon says nothing about the container.
        self.host.docker_down = True
        with self.assertRaisesRegex(PoolError, "repair refused"):
            self.pool().repair("slot-00", self.lease_grant("repair"))
        self.host.docker_down = False
        self.assertEqual(self.pool().repair("slot-00", self.lease_grant("repair"))["state"], "free")

    def test_an_unanswered_launch_is_not_reported_as_cleaned(self):
        for answer in (None, redroid.CommandResult(-9)):
            def runner(args, answer=answer, **kwargs):
                if args[1] != "run":
                    return self.host(args, **kwargs)
                if answer is None:
                    raise redroid.subprocess.TimeoutExpired(args, 1)
                return answer
            with self.subTest(answer=answer):
                supervisor = redroid.RedroidSupervisor(output_dir=self.root, runner=runner, docker_path=self.docker)
                supervisor.deadline = time.monotonic() + 10
                with self.assertRaises(redroid.RedroidError):
                    supervisor._launch_container()
                supervisor._cleanup()
                self.assertIn("never confirmed", supervisor.receipt["cleanup_refused"])

    def test_the_next_boot_removes_a_container_that_appeared_after_repair(self):
        self.host.launch_hangs = True
        with self.assertRaisesRegex(PoolError, "timed out.*cleanup_refused"):
            self.acquire("fresh")
        self.host.launch_hangs = False
        self.pool().repair("slot-00", self.lease_grant("repair"))
        self.host.containers.update(self.host.late)
        late, = self.host.late
        self.acquire("fresh")
        self.assertNotIn(late, self.host.containers)
        self.assertEqual(len(self.host.containers), 1)

    def test_clean_without_a_template_keeps_the_slot_free(self):
        with self.assertRaisesRegex(PoolError, "stopped-clean template"):
            self.acquire("clean")
        self.assertEqual(self.slot()["state"], "free")

    def test_recovery_refuses_a_slot_whose_boot_is_still_running(self):
        attempts = []

        def wait_ready(supervisor):
            supervisor.adb_connected = True
            try:
                self.pool().recover_stale("slot-00", self.lease_grant("recover"))
            except PoolError as exc:
                attempts.append(str(exc))
        with patch.object(redroid.RedroidSupervisor, "_wait_ready", wait_ready):
            self.assertEqual(self.acquire("fresh")["state"], "ready")
        self.assertEqual(attempts, ["boot owner is still active"])
        self.assertNotIn("boot_pid", self.slot())

        # The same record is recoverable once that process is gone.
        run_id = str(uuid.uuid4())
        pool = self.pool()
        with pool._locked() as state:
            state["slots"][0].update({"state": "booting", "run_id": run_id, "boot_pid": os.getpid(),
                                      "container_name": f"ashnazg-redroid-{run_id}",
                                      "boot_start_identity": "an-earlier-process"})
            pool._write_state(state)
        self.assertEqual(pool.recover_stale("slot-00", self.lease_grant("recover"))["state"], "free")

    def test_a_late_boot_cannot_publish_over_the_slots_next_run(self):
        next_run = str(uuid.uuid4())
        for boot_fails in (False, True):
            with self.subTest(boot_fails=boot_fails):
                def wait_ready(_supervisor, boot_fails=boot_fails):
                    pool = self.pool()
                    with pool._locked() as state:
                        state["slots"][0].update({"run_id": next_run, "session_id": "next", "state": "ready",
                                                  "container_name": f"ashnazg-redroid-{next_run}"})
                        pool._write_state(state)
                    if boot_fails:
                        raise redroid.RedroidError("late failure")
                with patch.object(redroid.RedroidSupervisor, "_wait_ready", wait_ready):
                    with self.assertRaises(PoolError):
                        self.acquire("fresh")
                slot = self.slot()
                self.assertEqual((slot["run_id"], slot["session_id"], slot["state"]), (next_run, "next", "ready"))
                self.assertEqual(self.host.containers, {})
                pool = self.pool()
                with pool._locked() as state:
                    state["slots"][0].update({"state": "free", "run_id": None, "container_name": None,
                                              "session_id": None, "owner_id": None, "generation": None})
                    pool._write_state(state)
                (self.root / "slot-00/data").rename(self.root / f"retired-{uuid.uuid4()}")

    def test_the_template_is_replaced_while_the_pool_lock_is_held(self):
        self.template()
        held = []
        original = Path.replace

        def replace(path, target):
            if Path(target) == self.root / "template":
                with (self.root / "pool.lock").open("rb") as stream:
                    try:
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        held.append(False)
                    except BlockingIOError:
                        held.append(True)
            return original(path, target)
        with patch.object(Path, "replace", replace):
            self.template()
        self.assertEqual(held, [True])


@unittest.skipUnless(os.environ.get("ASHNAZG_BIN"), "needs the built CLI")
class ExpiredLeaseCliTests(unittest.TestCase):
    """The CLI, its embedded worker and the host's Docker.

    The worker resolves Docker from the system path only. Each container name is
    random, so Docker is asked about containers that do not exist.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        for name in ("pool", "worktree", "other-worktree"):
            (self.base / name).mkdir(mode=0o700)
        self.bootstrap = self.base / "binder-bootstrap"
        self.bootstrap.write_bytes(b"bootstrap")
        self.bootstrap.chmod(0o700)
        self.environment = dict(os.environ, ASHNAZG_STATE_ROOT=str(self.base / "state"))
        docker = shutil.which("docker", path="/usr/bin:/bin")
        if docker is None or "no such" not in subprocess.run(
                [docker, "inspect", f"ashnazg-redroid-{uuid.uuid4()}"],
                capture_output=True, text=True, timeout=30).stderr.lower():
            self.skipTest("needs a Docker daemon that answers")

    def cli(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def start_lease(self, owner, worktree):
        proof = self.base / f"{owner}.proof"
        session = self.cli("session", "start", "--worktree", str(self.base / worktree), "--owner-id", owner,
                           "--backend", "redroid", "--mode", "fresh", "--client-kind", "cli",
                           "--ttl-seconds", "300", "--owner-pid", str(os.getpid()), "--proof-out", str(proof))
        return session["session_id"], ["--session-id", session["session_id"], "--generation", "1",
                                       "--owner-id", owner, "--proof-file", str(proof)]

    def expired_lease(self, *slot_states, endpoints=()):
        """Start a lease, give it one slot per state and let it expire."""
        session_id, self.lease = self.start_lease("agent-a", "worktree")
        self.record = self.base / "state/sessions" / session_id / "lease.json"
        value = json.loads(self.record.read_text())
        value.update(expires_at_ms=0, drained=False,
                     endpoints=[{"name": "adb", "address": address} for address in endpoints])
        self.record.write_text(json.dumps(value))
        self.size = len(slot_states)
        self.fill_pool("pool", session_id, slot_states)

    def fill_pool(self, directory, session_id, slot_states):
        pool = RedroidPool(self.base / directory, size=len(slot_states), binder_bootstrap=self.bootstrap,
                           supervisor_factory=lambda spec: None)
        with pool._locked() as state:
            for slot, slot_state in zip(state["slots"], slot_states):
                run_id = str(uuid.uuid4())
                slot.update({"state": slot_state, "run_id": run_id, "container_name": f"ashnazg-redroid-{run_id}",
                             "session_id": session_id, "owner_id": "agent-a", "generation": 1})
                if slot_state == "quarantined":
                    pool._quarantine(slot, "Docker was unreachable")
            pool._write_state(state)

    def lease_state(self):
        value = json.loads(self.record.read_text())
        return value["state"], value["drained"], [item["address"] for item in value["endpoints"]]

    def run_cli(self, *args):
        return subprocess.run([os.environ["ASHNAZG_BIN"], *args], env=self.environment, cwd=self.base,
                              capture_output=True, text=True, timeout=60)

    def pool_args(self, operation, *extra):
        return ["pool", "--state-dir", str(self.base / "pool"), "--size", str(self.size),
                "--binder-bootstrap", str(self.bootstrap), operation, *self.lease, *extra]

    def slot_states(self):
        return [slot["state"] for slot in json.loads((self.base / "pool/pool.json").read_text())["slots"]]

    def test_a_slot_left_behind_by_a_failed_release_is_repairable_after_expiry(self):
        self.expired_lease("quarantined", endpoints=["127.0.0.1:5555"])
        repaired = self.cli(*self.pool_args("repair", "--slot-id", "slot-00"))
        self.assertEqual(repaired["state"], "free")
        self.assertEqual(json.loads(self.record.read_text())["endpoints"], [])
        self.cli("session", "drain", *self.lease)
        self.assertEqual(self.cli("session", "release", *self.lease)["state"], "released")

    def test_repairing_one_slot_keeps_a_lease_that_still_owns_another(self):
        # The retried acquire booted slot-01, but its endpoint was never published.
        self.expired_lease("quarantined", "ready")
        self.cli(*self.pool_args("repair", "--slot-id", "slot-00"))
        self.assertFalse(json.loads(self.record.read_text())["drained"])
        self.cli("session", "drain", *self.lease)
        refused = self.run_cli("session", "release", *self.lease)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("backend_not_drained", refused.stderr)
        self.cli(*self.pool_args("release"))
        self.assertEqual(self.slot_states(), ["free", "free"])
        self.assertEqual(json.loads(self.record.read_text())["state"], "released")

    def test_releasing_one_slot_keeps_a_lease_that_still_owns_another(self):
        self.expired_lease("ready", "quarantined", endpoints=["127.0.0.1:5555"])
        partial = self.run_cli(*self.pool_args("release"))
        self.assertNotEqual(partial.returncode, 0)
        self.assertIn("still holds slot-01 (quarantined)", partial.stderr)
        self.assertEqual(self.slot_states(), ["free", "quarantined"])
        # The next lease gets slot-00, so its port must be free as well.
        self.assertEqual(self.lease_state(), ("draining", False, []))
        self.cli(*self.pool_args("repair", "--slot-id", "slot-01"))
        self.assertEqual(self.slot_states(), ["free", "free"])
        self.assertEqual(self.cli("session", "release", *self.lease)["state"], "released")

    def test_repairing_the_published_slot_frees_its_port_for_other_leases(self):
        self.expired_lease("quarantined", "quarantined", endpoints=["127.0.0.1:5555"])
        self.cli(*self.pool_args("repair", "--slot-id", "slot-00"))
        self.assertEqual(self.lease_state(), ("active", False, []))

    def test_freeing_a_slot_in_one_pool_keeps_the_endpoint_of_another(self):
        self.expired_lease("quarantined", endpoints=["127.0.0.1:6001"])
        self.cli(*self.pool_args("repair", "--slot-id", "slot-00"))
        self.assertEqual(self.lease_state(), ("active", False, ["127.0.0.1:6001"]))

    def test_a_refused_acquire_leaves_a_lease_that_can_end(self):
        _, lease = self.start_lease("agent-b", "other-worktree")
        refused = self.run_cli("pool", "--state-dir", str(self.base / "pool"), "--binder-bootstrap",
                               str(self.bootstrap), "acquire", *lease, "--mode", "clean")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("requires a stopped-clean template", refused.stderr)
        self.cli("session", "drain", *lease)
        self.assertEqual(self.cli("session", "release", *lease)["state"], "released")

    def test_status_reports_a_slot_that_is_resetting(self):
        self.expired_lease("resetting")
        status = self.cli("pool", "--state-dir", str(self.base / "pool"), "status")
        self.assertEqual((status["active"], status["ready"]), (1, 0))


class PoolMeasurementTests(unittest.TestCase):
    def test_the_tree_digest_does_not_follow_directory_listing_order(self):
        scandir = os.scandir

        class Reversed:
            def __init__(self, path):
                with scandir(path) as entries:
                    self.entries = iter(sorted(entries, key=lambda entry: entry.name, reverse=self.reverse))

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def close(self):
                return None

            def __iter__(self):
                return self

            def __next__(self):
                return next(self.entries)

        with tempfile.TemporaryDirectory() as temp:
            for name in ("a", "b", "c"):
                (Path(temp) / name).mkdir()
                (Path(temp) / name / "file").write_text(name)
            digests = set()
            for reverse in (False, True):
                Reversed.reverse = reverse
                with patch.object(os, "scandir", Reversed):
                    digests.add(_tree_digest(Path(temp)))
            self.assertEqual(len(digests), 1)

    def test_one_sample_detects_pressure_the_kernel_measured_for_a_minute(self):
        def sample(line):
            return PressureMonitor(memory_psi=lambda: line, memory_events=lambda: None,
                                   battery=lambda: None).sample()
        self.assertTrue(sample("some avg10=40.00 avg60=25.00 avg300=9.00 total=3\n")["pressure"])
        self.assertFalse(sample("some avg10=40.00 avg60=4.00 avg300=1.00 total=3\n")["pressure"])
        self.assertFalse(sample("some avg10=2.00 avg60=25.00 avg300=9.00 total=3\n")["pressure"])


if __name__ == "__main__":
    unittest.main()
