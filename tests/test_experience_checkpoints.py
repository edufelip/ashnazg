import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.experience.checkpoints import branch_from_seed
from tests.fixtures.experience.support import make_seed


class CheckpointTests(unittest.TestCase):
    def test_pinned_branches_share_the_assertion_but_not_writes(self):
        seed = Path(__file__).parent / "fixtures/experience/seed-state"
        pin = hashlib.sha256((seed / "checkpoint.json").read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            options = dict(seed_value=7, expected_parent_sha256=pin, expected_generation=0,
                           expected_screen="home", expected_visible="counter")
            a, b = [branch_from_seed(seed, root / name, branch=name, **options)
                    for name in ("left", "right")]
            self.assertEqual(a["parent_sha256"], pin)
            self.assertEqual(a["generation"], 1)
            self.assertEqual(a["starting_assertion"], b["starting_assertion"])
            self.assertEqual(a["state_sha256"], b["state_sha256"])
            self.assertNotEqual(a["branch_sha256"], b["branch_sha256"])
            for i, name in enumerate(("left", "right"), 1):
                path = root / name / "data.json"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(path.read_bytes())["count"], 0)
                path.write_text(json.dumps({"count": i}))
            self.assertEqual(json.loads((root / "left/data.json").read_bytes())["count"], 1)
            self.assertEqual(json.loads((seed / "data.json").read_bytes())["count"], 0)

    def test_branch_refuses_unrelated_or_changed_seed_before_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seed = make_seed(root / "seed")
            for options in ({"expected_parent_sha256": "a"*64}, {"expected_generation": 2},
                            {"expected_screen": "login", "expected_visible": "counter"},
                            {"expected_screen": "home", "expected_visible": "missing"}):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    branch_from_seed(seed, root / "out", branch="test", seed_value=1, **options)
                self.assertFalse((root / "out").exists())
            (seed / "data.json").write_text('{"count":2}')
            with self.assertRaisesRegex(ValueError, "modified"):
                branch_from_seed(seed, root / "out", branch="test", seed_value=1)
            self.assertFalse((root / "out").exists())

    def test_derived_generation_and_branch_identity_are_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_seed(root / "seed")
            child = branch_from_seed(source, root / "child", branch="a", seed_value=1)
            next_branch = branch_from_seed(root / "child", root / "next", branch="b", seed_value=2,
                                           expected_generation=1)
            self.assertEqual(next_branch["generation"], 2)
            child["generation"] = 3
            (root / "child/checkpoint.json").write_text(json.dumps(child))
            with self.assertRaisesRegex(ValueError, "identity"):
                branch_from_seed(root / "child", root / "invalid", branch="b", seed_value=2)

    def test_branch_is_private_deterministic_and_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = make_seed(root / "seed")
            left = branch_from_seed(seed, root / "left", branch="base", seed_value=7)
            right = branch_from_seed(seed, root / "right", branch="copy", seed_value=7)
            self.assertEqual(left["state_sha256"], right["state_sha256"])
            (root / "left/data.json").write_text('{"count":1}', encoding="utf-8")
            self.assertEqual((root / "right/data.json").read_text(), '{"count":0}\n')

    def test_branch_rejects_existing_destination_and_symlink_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = make_seed(root / "seed")
            (root / "existing").mkdir()
            with self.assertRaisesRegex(ValueError, "fresh"):
                branch_from_seed(seed, root / "existing", branch="x", seed_value=1)
            (seed / "evil").symlink_to(seed / "data.json")
            with self.assertRaisesRegex(ValueError, "symlink"):
                branch_from_seed(seed, root / "other", branch="x", seed_value=1)

    def test_branch_requires_verified_checkpoint_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = root / "seed"
            seed.mkdir()
            (seed / "data.json").write_text('{}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "manifest"):
                branch_from_seed(seed, root / "branch", branch="x", seed_value=1)

    def test_branch_rejects_credential_named_seed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = make_seed(root / "seed")
            secret = seed / "api-key.txt"
            secret.write_text("token=secret\n", encoding="utf-8")
            files = []
            for name in ("data.json", "screen.json", "api-key.txt"):
                raw = (seed / name).read_bytes()
                files.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest()})
            files.sort(key=lambda item: item["path"])
            state = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            (seed / "checkpoint.json").write_text(json.dumps(
                {"schema": 1, "source_kind": "disposable_mock", "files": files, "state_sha256": state}),
                encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "credential"):
                branch_from_seed(seed, root / "branch", branch="x", seed_value=1)

