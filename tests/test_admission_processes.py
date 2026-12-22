import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class AdmissionProcessTests(unittest.TestCase):
    """Small local-only checks for the user-scoped admission ledger.

    These tests do not start a device or a service.  They use the CLI's
    already-booted lease protocol and skip when the current host reports
    pressure or lacks one usable slot, rather than treating host contention as
    a scheduler failure.
    """

    def setUp(self):
        binary = os.environ.get("ASHNAZG_BIN", str(ROOT / "target/debug/ashnazg"))
        if not Path(binary).is_file():
            self.skipTest("debug CLI is not built")
        self.binary = binary
        self.home = tempfile.TemporaryDirectory(prefix="ashnazg-admission-test-")
        self.addCleanup(self.home.cleanup)
        self.env = dict(os.environ, HOME=self.home.name,
                        ASHNAZG_STATE_ROOT=str(Path(self.home.name) / "state"))

    def capacity(self, *, interactive=False):
        args = [self.binary, "capacity"]
        if interactive:
            args.append("--interactive")
        result = subprocess.run(args, env=self.env,
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)

    def hold(self, owner, project, timeout=5, *, interactive=False, resources=()):
        args = [self.binary, "capacity", "--hold", owner, "--project", project,
                "--timeout", str(timeout)]
        if interactive:
            args.append("--interactive")
        for resource in resources:
            args.extend(("--resource", resource))
        process = subprocess.Popen(args, env=self.env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True)
        line = process.stdout.readline().strip()
        if not line:
            stderr = process.stderr.read().strip()
            process.kill()
            process.wait()
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()
            raise AssertionError(f"admission did not issue a lease: {stderr}")
        return process, json.loads(line)

    @staticmethod
    def ready(process):
        process.stdin.write("ready\n")
        process.stdin.flush()
        reply = process.stdout.readline().strip()
        if json.loads(reply).get("ok") is not True:
            raise AssertionError(f"unexpected ready reply: {reply}")

    @staticmethod
    def release(process):
        if process.poll() is None:
            process.stdin.write("released\n")
            process.stdin.flush()
            process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()

    def ledger(self):
        return json.loads(
            (Path(self.home.name) / ".ashnazg-admission/ledger.json").read_text())

    def disposal_proof(self, reservation_id, *, independent=True, mismatch=False):
        ledger = self.ledger()
        request = next(
            entry for entry in ledger["held"] + ledger["quarantined"]
            if entry["id"] == reservation_id)
        proof = {
            "schema": 1,
            "reservation_id": reservation_id,
            "session_id": request["session_id"],
            "generation": request["session_generation"],
            "owner_id": request["session_owner_id"],
            "owner_pid": request["holder_pid"],
            "owner_start_time": request["holder_start_time"],
            "verified_by": "independent-disposal-verifier" if independent else request["session_owner_id"],
            "backend_disposed": True,
            "endpoints_closed": True,
            "credentials_reset": True,
            "process_group_empty": True,
        }
        if mismatch:
            proof["generation"] += 1
        path = Path(self.home.name) / f"{reservation_id}.disposal.json"
        path.write_text(json.dumps(proof))
        path.chmod(0o600)
        return path

    def reconcile(self, reservation_id, proof):
        return subprocess.run(
            [self.binary, "capacity", "--reconcile", reservation_id,
             "--disposal-proof", str(proof)],
            env=self.env, capture_output=True, text=True, timeout=8)

    def test_dead_grant_reader_never_consumes_a_slot(self):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as abandoned:
            result = subprocess.run(
                [self.binary, "capacity", "--hold", "abandoned", "--timeout", "1"],
                env=self.env, stdin=subprocess.DEVNULL, stdout=abandoned, stderr=subprocess.PIPE,
                text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("grant reader disconnected", result.stderr)
        self.assertEqual(self.ledger()["queue"], [])
        self.assertEqual(self.ledger()["held"], [])
        self.assertFalse((Path(self.env["ASHNAZG_STATE_ROOT"]) / "sessions").exists())

    def test_waiter_disconnect_and_death_only_cancel_queued_reservations(self):
        if not self.capacity()["available"]:
            self.skipTest("requires one healthy slot")
        owner, _ = self.hold("owner", "project-a")
        try:
            held = self.ledger()["held"]
            for name in ("disconnected", "killed"):
                with self.subTest(name=name):
                    waiter = subprocess.Popen(
                        [self.binary, "capacity", "--hold", name, "--timeout", "10"],
                        env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, text=True)
                    try:
                        deadline = time.monotonic() + 3
                        while not self.ledger()["queue"] and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertEqual([q["holder_pid"] for q in self.ledger()["queue"]],
                                         [waiter.pid])
                        if name == "disconnected":
                            waiter.stdout.close()
                            self.assertNotEqual(waiter.wait(timeout=3), 0)
                            self.assertIn("grant reader disconnected", waiter.stderr.read())
                            self.assertEqual(self.ledger()["queue"], [])
                        else:
                            self.stop(waiter)
                        self.assertEqual(self.capacity()["queued"], 0)
                        self.assertEqual(self.ledger()["held"], held)
                    finally:
                        self.stop(waiter)
        finally:
            self.release(owner)

    def test_fixture_digest_is_immutable_and_refusal_preserves_cleanup_channel(self):
        if not self.capacity()["available"]:
            self.skipTest("requires one healthy slot")
        holder, _ = self.hold("fixture", "project")
        try:
            def exchange(line):
                holder.stdin.write(line + "\n")
                holder.stdin.flush()
                return json.loads(holder.stdout.readline())

            digest, other = "a" * 64, "b" * 64
            self.assertFalse(exchange("check-fixture " + digest)["ok"])
            self.assertTrue(exchange("bind-fixture " + digest)["ok"])
            self.assertFalse(exchange("bind-fixture " + other)["ok"])
            self.assertFalse(exchange("check-fixture " + other)["ok"])
            self.assertTrue(exchange("check-fixture " + digest)["ok"])
            released = exchange("released-json")
            self.assertEqual(released["state"], "released")
            self.assertEqual(released["app_identity"],
                             {"bundle_id": "dev.ashnazg.fixture", "digest": digest})
            self.assertEqual(holder.wait(timeout=5), 0)
            self.assertEqual(self.capacity()["held"], 0)
        finally:
            self.stop(holder)

    def test_expired_lease_refuses_work_but_still_releases_its_slot(self):
        if not self.capacity()["available"]:
            self.skipTest("requires one healthy slot")
        process, lease = self.hold("expired", "project-a")
        self.addCleanup(self.stop, process)
        self.ready(process)
        record = (Path(self.env["ASHNAZG_STATE_ROOT"]) / "sessions" / lease["session_id"]
                  / "lease.json")
        value = json.loads(record.read_text())
        value["expires_at_ms"] = 0
        record.write_text(json.dumps(value))

        process.stdin.write("check\n")
        process.stdin.flush()
        self.assertEqual(json.loads(process.stdout.readline()), {"ok": False})
        # The guest is still this holder's to dispose of, until a recovery.
        for generation, allowed in ((value["generation"] + 1, False), (value["generation"], True)):
            record.write_text(json.dumps(dict(value, generation=generation)))
            process.stdin.write("teardown\n")
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline()), {"ok": allowed})
        self.assertEqual(len(self.ledger()["held"]), 1)
        process.stdin.write("released-json\n")
        process.stdin.flush()
        self.assertEqual(json.loads(process.stdout.readline())["state"], "released")
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertEqual(self.ledger()["held"], [])

    def test_separate_projects_share_one_ledger_and_release_cleanly(self):
        report = self.capacity()
        if report["limit"]["pressure"] or report["available"] < 2:
            self.skipTest("host has no two-slot pressure-free admission window")
        try:
            first, first_lease = self.hold("a1", "project-a")
        except AssertionError as error:
            if "capacity unavailable" in str(error):
                self.skipTest("host pressure changed before the first lease")
            raise
        second = None
        try:
            self.ready(first)
            try:
                second, second_lease = self.hold("b1", "project-b")
            except AssertionError as error:
                if "capacity unavailable" in str(error):
                    self.skipTest("host pressure changed before the second lease")
                raise
            self.ready(second)
            self.assertNotEqual(first_lease["session_id"], second_lease["session_id"])
            self.assertEqual(first_lease["generation"], 1)
            self.assertEqual(second_lease["generation"], 1)
            self.release(second)
            self.release(first)
            ledger = json.loads(
                (Path(self.home.name) / ".ashnazg-admission/ledger.json").read_text())
            self.assertEqual(ledger["held"], [])
            self.assertEqual(ledger["queue"], [])
            self.assertEqual(ledger["last"], "project-b")
        finally:
            if second is not None:
                self.stop(second)
            self.stop(first)

    def test_unready_boot_keeps_the_single_boot_permit(self):
        report = self.capacity()
        if report["limit"]["pressure"] or report["available"] < 1:
            self.skipTest("host has no pressure-free admission window")
        try:
            first, _ = self.hold("boot-a", "project-a")
        except AssertionError as error:
            if "capacity unavailable" in str(error):
                self.skipTest("host pressure changed before the boot lease")
            raise
        try:
            second = subprocess.run(
                [self.binary, "capacity", "--hold", "boot-b", "--project", "project-b",
                 "--timeout", "1"], env=self.env, capture_output=True, text=True)
            self.assertNotEqual(second.returncode, 0)
            self.assertIn("capacity unavailable", second.stderr)
            ledger = json.loads(
                (Path(self.home.name) / ".ashnazg-admission/ledger.json").read_text())
            self.assertEqual(len(ledger["held"]), 1)
            self.assertTrue(ledger["held"][0]["booting"])
        finally:
            self.stop(first)

    def test_local_interactive_reserve_survives_batch_contention(self):
        # Only these isolated child processes have a local developer policy.
        self.env.pop("CI", None)
        self.env["ASHNAZG_KEEP_INTERACTIVE"] = "1"
        report = self.capacity()
        if report["limit"]["pressure"] or report["limit"]["cap"] < 2 or report["available"] < 1:
            self.skipTest("local reserve requires two healthy slots")
        self.assertEqual(report["limit"]["reserve"], 1)
        held = []
        try:
            for index in range(report["limit"]["cap"] - 1):
                process, _ = self.hold(f"job-{index}", "batch")
                held.append(process)
                self.ready(process)
            if self.capacity(interactive=True)["available"] == 0:
                self.skipTest("pressure changed during admission")
            self.assertEqual(self.capacity()["available"], 0)
            blocked = subprocess.run([self.binary, "capacity", "--hold", "extra", "--project", "batch",
                                      "--timeout", "1"], env=self.env, input="", capture_output=True,
                                     text=True, timeout=8)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("capacity unavailable", blocked.stderr)
            process, _ = self.hold("developer", "foreground", interactive=True)
            held.append(process)
            self.ready(process)
            self.assertEqual(self.capacity()["held"], len(held))
        except AssertionError as error:
            if str(error).startswith("admission did not issue a lease") and "capacity unavailable" in str(error):
                self.skipTest("host capacity changed during the reserve test")
            raise
        finally:
            for worker in reversed(held):
                self.release(worker)
        self.assertEqual((self.capacity()["held"], self.capacity()["queued"]), (0, 0))

    def test_conflicting_resource_waits_for_the_current_owner_to_release(self):
        if self.capacity()["available"] < 2:
            self.skipTest("requires two healthy slots")
        first, _ = self.hold("existing", "project-a", resources=("app.demo", "role.test"))
        try:
            self.ready(first)
            blocked = subprocess.run([self.binary, "capacity", "--hold", "waiting", "--project", "project-b",
                                      "--resource", "role.test", "--timeout", "1"], env=self.env,
                                     input="", capture_output=True, text=True, timeout=8)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("capacity unavailable", blocked.stderr)
            if not self.capacity()["available"]:
                self.skipTest("no spare slot while observing exclusivity")
            other, _ = self.hold("unrelated", "project-c", resources=("role.unrelated",))
            self.release(other)
        finally:
            self.release(first)
        successor, _ = self.hold("next", "project-b", resources=("role.test",))
        self.release(successor)
        self.assertEqual(self.capacity()["held"], 0)

    def test_dead_holder_reconciliation_requires_complete_disposal_proof(self):
        if self.capacity()["available"] < 1:
            self.skipTest("requires one healthy slot")
        process, _ = self.hold("dead-holder", "project-a")
        try:
            proof = self.disposal_proof("dead-holder")
            self.stop(process)
            result = self.reconcile("dead-holder", proof)
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads(result.stdout)
            self.assertEqual(response["reservation_id"], "dead-holder")
            self.assertTrue(response["reconciled"])
            ledger = self.ledger()
            self.assertEqual(ledger["held"], [])
            self.assertEqual(ledger["quarantined"], [])
            self.assertEqual(self.capacity()["quarantined"], 0)
        finally:
            self.stop(process)

    def test_live_holder_reconciliation_keeps_the_reservation_held(self):
        if self.capacity()["available"] < 1:
            self.skipTest("requires one healthy slot")
        process, _ = self.hold("live-holder", "project-a")
        try:
            proof = self.disposal_proof("live-holder")
            result = self.reconcile("live-holder", proof)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("owner process is still alive", result.stderr)
            ledger = self.ledger()
            self.assertEqual([entry["id"] for entry in ledger["held"]], ["live-holder"])
            self.assertEqual(ledger["quarantined"], [])
        finally:
            self.release(process)

    def test_mismatched_disposal_proof_quarantines_only_the_target(self):
        if self.capacity()["available"] < 1:
            self.skipTest("requires one healthy slot")
        process, _ = self.hold("foreign-holder", "project-a")
        try:
            proof = self.disposal_proof("foreign-holder", mismatch=True)
            self.stop(process)
            result = self.reconcile("foreign-holder", proof)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("reservation quarantined", result.stderr)
            ledger = self.ledger()
            self.assertEqual(ledger["held"], [])
            self.assertEqual([entry["id"] for entry in ledger["quarantined"]],
                             ["foreign-holder"])
            self.assertGreaterEqual(self.capacity()["quarantined"], 1)
            corrected = self.disposal_proof("foreign-holder")
            retry = self.reconcile("foreign-holder", corrected)
            self.assertEqual(retry.returncode, 0, retry.stderr)
            self.assertEqual(self.ledger()["quarantined"], [])
        finally:
            self.stop(process)


if __name__ == "__main__":
    unittest.main()
