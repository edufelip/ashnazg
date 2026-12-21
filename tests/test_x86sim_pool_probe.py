import json
import hashlib
import os
import stat
import tempfile
import unittest
from pathlib import Path

from scripts.x86sim_pool_probe import (PoolProbeError, _Trial, _assert_active_status,
                                      _prepare_scenario, documented_commands, run_probe)


def fake_pool_cli(base: Path) -> Path:
    cli = base / "fake-pool.py"
    state = base / "leases.json"
    cli.write_text(
        """#!/usr/bin/env python3
import json, pathlib, sys, os
base = pathlib.Path(__file__).parent
log = base / 'argv.jsonl'
state_path = base / 'leases.json'
try:
    stored = json.loads(state_path.read_text())
    state = stored.get('leases', []) if isinstance(stored, dict) else stored
    next_id = stored.get('next', 0) if isinstance(stored, dict) else 0
except FileNotFoundError:
    state, next_id = [], 0
log.open('a').write(json.dumps(sys.argv[1:]) + '\\n')
args = sys.argv[1:]
if args == ['--version']:
    print('x86sim 0.13.1')
    print('data', os.environ['X86SIM_DATA'])
    print('cache', os.environ['X86SIM_CACHE'])
    raise SystemExit(0)
if args in (['--help'], ['pool', '--help']):
    print('pool up take status release down --delete --json --help'); raise SystemExit(0)
if '--help' in args:
    raise SystemExit(1)
if args == ['check', '--json']:
    report = {'schema': 1, 'ready': True, 'checks': [], 'phones': [],
              'limits': {'can_boot': True, 'limits': {'max_devices': 1, 'min_free_mb': 6144},
                         'usage': {'devices': 0}}}
    if (base / 'check.json').exists():
        report.update(json.loads((base / 'check.json').read_text()))
    print(json.dumps(report)); raise SystemExit(0)
if args[:2] == ['pool', 'up']:
    print(json.dumps({'status': 'up'})); raise SystemExit(0)
if args[:2] == ['pool', 'take']:
    next_id += 1
    free = next((item for item in state if not item.get('active')), None)
    phone = free['phone'] if free else 'device-' + str(next_id)
    directory = pathlib.Path(os.environ['X86SIM_DATA']) / phone
    directory.mkdir(mode=0o700, exist_ok=True)
    lease = {'id': 'member-' + phone, 'phone': phone, 'path': str(directory), 'state': 'leased', 'active': True, 'ready': True}
    if free:
        free.update(lease)
    else:
        state.append(lease)
    state_path.write_text(json.dumps({'leases': state, 'next': next_id})); print(json.dumps(lease)); raise SystemExit(0)
if args[:2] == ['pool', 'status']:
    print(json.dumps({'schema': 1, 'members': state})); raise SystemExit(0)
if args[:2] == ['pool', 'release'] and len(args) == 5 and args[3:] == ['--reset', 'erase']:
    phone = args[2]
    for item in state:
        if item['phone'] == phone and item.get('active'):
            item['active'] = False
            item['state'] = 'free'
            if not (base / 'retain').exists():
                for marker in pathlib.Path(item['path']).glob('.ashnazg-trial-*'):
                    marker.unlink()
    state_path.write_text(json.dumps({'leases': state, 'next': next_id})); print('released ' + phone, file=sys.stderr); raise SystemExit(0)
if args[:2] == ['pool', 'down'] and args[2:] == ['--delete']:
    if any(item.get('active') for item in state): print('busy', file=sys.stderr); raise SystemExit(3)
    print('deleted', file=sys.stderr); raise SystemExit(0)
print('unexpected', file=sys.stderr); raise SystemExit(2)
"""
    )
    cli.chmod(0o700)
    return cli


def fake_upstream(base: Path) -> Path:
    upstream = base / "upstream"
    (upstream / "docs").mkdir(parents=True)
    (upstream / "docs" / "USAGE.md").write_text(
        "## Device pool\n"
        "x86sim pool up 1\n"
        "phone=$(x86sim pool take)\n"
        "x86sim pool release \"$phone\"\n"
        "x86sim pool status\n"
        "x86sim pool down --delete\n"
    )
    return upstream


class X86SimPoolProbeTests(unittest.TestCase):
    def test_scenario_readiness_is_required_before_allocation(self):
        for value in ({"ready": False, "checks": [{"name": "Darling user namespace", "level": "fail"}]},
                      {"schema": True}, {"checks": [{"name": "runtime", "level": "fail"}]},
                      {"phones": ["existing"]}, {"limits": {}},
                      {"limits": {"can_boot": True, "limits": {"min_free_mb": 3072, "max_devices": 1},
                                  "usage": {"devices": 0}}}):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as raw:
                base = Path(raw)
                cli = fake_pool_cli(base)
                upstream = fake_upstream(base)
                root = base / "probe"
                root.mkdir(mode=0o700)
                (base / 'check.json').write_text(json.dumps(value))
                with self.assertRaisesRegex(PoolProbeError, 'preflight'):
                    run_probe(cli, root, count=1, documented=documented_commands(upstream), upstream=upstream)
                journal = root / "one-1" / "commands.jsonl"
                self.assertEqual([json.loads(line)["argv"] for line in journal.read_text().splitlines()],
                                 [["--version"], ["check", "--json"]])
                self.assertNotIn('["pool", "up"', (base / "argv.jsonl").read_text())
                self.assertNotIn("existing", journal.read_text())

    def test_second_scenario_cannot_exceed_observed_member_limit(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = base / "probe"
            root.mkdir(mode=0o700)
            cli, upstream = fake_pool_cli(base), fake_upstream(base)
            with self.assertRaisesRegex(PoolProbeError, 'preflight'):
                run_probe(cli, root, count=1, count_two=1,
                          documented=documented_commands(upstream), upstream=upstream)
            self.assertNotIn('["pool", "up", "2"', (base / "argv.jsonl").read_text())

    def test_simulated_two_member_engine_keeps_sibling_ready(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = base / "probe"
            root.mkdir(mode=0o700)
            cli, upstream = fake_pool_cli(base), fake_upstream(base)
            (base / "check.json").write_text(json.dumps({
                "limits": {"can_boot": True, "limits": {"min_free_mb": 6144, "max_devices": 2},
                           "usage": {"devices": 0}}}))
            result = run_probe(cli, root, count=1, count_two=1,
                               documented=documented_commands(upstream), upstream=upstream)
            self.assertTrue(result["two"]["remaining_ready"])
            self.assertTrue(result["two"]["distinct"])
            self.assertEqual(result["two"]["cleanup"], "verified")

    def test_runtime_with_unconfirmed_effective_data_path_never_boots(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = base / "probe"
            root.mkdir(mode=0o700)
            cli = fake_pool_cli(base)
            cli.write_text(cli.read_text().replace("print('data', os.environ['X86SIM_DATA'])",
                                                   "print('data /foreign')"))
            upstream = fake_upstream(base)
            with self.assertRaisesRegex(PoolProbeError, "private data"):
                run_probe(cli, root, count=1, documented=documented_commands(upstream), upstream=upstream)
            self.assertNotIn('["pool", "up"', (base / "argv.jsonl").read_text())
            log = root / "attestation/commands.jsonl"
            self.assertNotIn("/foreign", log.read_text())
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_active_member_requires_both_identifiers_and_unambiguous_readiness(self):
        valid = dict(id="first", phone="pool-1", state="leased", ready=True)
        for rows in ([dict(valid, phone="pool-2")], [dict(valid, id="second")], [valid, valid],
                     [dict(valid, hung=True)], [dict(valid, parked=True)], [dict(valid, ready=False)]):
            with self.subTest(rows=rows), self.assertRaises(PoolProbeError):
                _assert_active_status({"members": rows}, phone="pool-1", identity="first", ready=True)

    def test_probe_detects_retained_marker_after_apparently_successful_erase(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = base / "probe"
            root.mkdir(mode=0o700)
            cli = fake_pool_cli(base)
            upstream = fake_upstream(base)
            (base / "retain").touch()
            with self.assertRaisesRegex(PoolProbeError, "marker survived"):
                run_probe(cli, root, count=1, documented=documented_commands(upstream), upstream=upstream)
            self.assertNotIn('["pool", "down"', (base / "argv.jsonl").read_text())

    def test_stale_handle_and_changed_owner_cannot_release(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "private"
            _prepare_scenario(root)
            trial = _Trial(root)
            handle = trial.observe({"members": [dict(id="member", phone="sim-1", state="leased",
                                                      ready=True)]}, "member", "sim-1")
            with self.assertRaisesRegex(PoolProbeError, "stale"):
                trial.release(None, {}, (handle[0], handle[1] + 1))
            (root / ".owner.json").write_text("ashnazg-x86sim-pool-v1-" + "a" * 32)
            with self.assertRaisesRegex(PoolProbeError, "stale"):
                trial.release(None, {}, handle)

    def test_requires_documented_commands_and_keeps_root_private(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "private"
            root.mkdir(mode=0o700)
            cli = fake_pool_cli(Path(raw))
            upstream = fake_upstream(Path(raw))
            receipt = run_probe(
                cli,
                root,
                count=1,
                documented={
                    "up": ["pool", "up", "--json"],
                    "take": ["pool", "take", "--json"],
                    "status": ["pool", "status", "--json"],
                    "release_reset_erase": ["pool", "release"],
                    "down_delete": ["pool", "down", "--delete"],
                },
                upstream=upstream,
            )
            self.assertEqual(receipt["one"]["leases"], 1)
            run = receipt["one"]["runs"][0]
            self.assertTrue(run["marker_erased"])
            self.assertEqual([s["generation"] for s in run["session_status"]], [1, 2])
            self.assertEqual(run["session_status"][0]["session_id"], run["session_status"][1]["session_id"])
            self.assertEqual([r["argv"] for r in receipt["attestation"]["help"]],
                             [["--version"], ["--help"], ["pool", "--help"]])
            self.assertEqual(receipt["one"]["cleanup"], "verified")
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
            argv = (Path(raw) / "argv.jsonl").read_text()
            self.assertNotIn(";", argv)

    def test_stages_verified_ios_cache_into_each_private_scenario(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            root = base / "private"
            root.mkdir(mode=0o700)
            cli = fake_pool_cli(base)
            upstream = fake_upstream(base)
            shared = base / "shared-cache"
            shared.mkdir(mode=0o700)
            content = b"cache input"
            marker = {
                "source_sha": "a" * 40,
                "lockfile_digest": "b" * 64,
                "toolchain": "rust-1.100.0-node-24.15.0",
                "platform": "linux-aarch64",
                "x86sim_version": "0.13.1",
                "artifacts": {"bundle.bin": hashlib.sha256(content).hexdigest()},
            }
            (shared / "CACHE.json").write_text(json.dumps(marker))
            (shared / "bundle.bin").write_bytes(content)
            (shared / "CACHE.json").chmod(0o600)
            (shared / "bundle.bin").chmod(0o600)
            receipt = run_probe(
                cli,
                root,
                count=1,
                documented={
                    "up": ["pool", "up", "--json"],
                    "take": ["pool", "take", "--json"],
                    "status": ["pool", "status", "--json"],
                    "release_reset_erase": ["pool", "release"],
                    "down_delete": ["pool", "down", "--delete"],
                },
                upstream=upstream,
                shared_cache=shared,
                cache_expected=marker,
            )
            self.assertTrue(receipt["one"]["runs"][0]["cache"]["shared_read_only"])
            events = receipt["one"]["runs"][0]["commands"]
            self.assertEqual([row["argv"] for row in events[:3]],
                             [["check", "--json"], ["check", "--json"], ["pool", "up", "1", "--json"]])
            self.assertEqual((shared / "bundle.bin").read_bytes(), content)

    def test_refuses_bad_documentation_and_nonprivate_root(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "private"
            root.mkdir(mode=0o700)
            cli = fake_pool_cli(Path(raw))
            upstream = fake_upstream(Path(raw))
            with self.assertRaises(PoolProbeError):
                run_probe(cli, root, count=1, documented={"up": ["wrong"]})
            with self.assertRaises(PoolProbeError):
                run_probe(
                    cli,
                    root,
                    count=1,
                    documented={
                        "up": ["pool", "up", "--json"],
                        "take": ["pool", "take", "--json"],
                        "status": ["pool", "status", "--json"],
                        "release_reset_erase": ["pool", "release"],
                        "down_delete": ["pool", "down", "--delete"],
                    },
                )
            root.chmod(0o755)
            with self.assertRaises(PoolProbeError):
                run_probe(
                    cli,
                    root,
                    count=1,
                    upstream=upstream,
                    documented={
                    "up": ["pool", "up", "--json"],
                    "take": ["pool", "take", "--json"],
                    "status": ["pool", "status", "--json"],
                        "release_reset_erase": ["pool", "release"],
                        "down_delete": ["pool", "down", "--delete"],
                    },
                )

