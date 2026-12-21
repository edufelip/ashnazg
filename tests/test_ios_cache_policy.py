import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from scripts.ios_cache_policy import CacheError, copy_no_follow, read_private_json, stage_read_only_cache


EXPECTED = {
    "source_sha": "a" * 40,
    "lockfile_digest": "b" * 64,
    "toolchain": "rust-1.100.0-node-24.15.0",
    "platform": "linux-aarch64",
    "x86sim_version": "0.13.1",
    "artifacts": {"bundle.bin": ""},
}


def marker_for(content=b"immutable"):
    marker = dict(EXPECTED)
    marker["artifacts"] = {"bundle.bin": hashlib.sha256(content).hexdigest()}
    return marker


class IosCachePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.shared = self.root / "shared"
        self.private = self.root / "private"
        self.shared.mkdir(mode=0o700)
        self.private.mkdir(mode=0o700)
        self.content = b"immutable"
        self.marker = marker_for(self.content)
        (self.shared / "CACHE.json").write_text(json.dumps(self.marker))
        (self.shared / "bundle.bin").write_bytes(self.content)
        for path in (self.shared / "CACHE.json", self.shared / "bundle.bin"):
            path.chmod(0o600)

    def tearDown(self):
        self.temp.cleanup()

    def test_stages_allowlisted_files_without_writing_shared_cache(self):
        before = hashlib.sha256((self.shared / "bundle.bin").read_bytes()).hexdigest()
        result = stage_read_only_cache(self.shared, self.private, self.marker)
        self.assertEqual(result["source_sha"], self.marker["source_sha"])
        self.assertTrue(result["shared_read_only"])
        self.assertEqual((self.private / "bundle.bin").read_bytes(), self.content)
        self.assertEqual(hashlib.sha256((self.shared / "bundle.bin").read_bytes()).hexdigest(), before)
        self.assertEqual((self.private / "bundle.bin").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.private / "CACHE.json").read_text(), (self.shared / "CACHE.json").read_text())

    def test_two_disposable_sessions_reuse_shared_bytes_without_shared_writes(self):
        first = stage_read_only_cache(self.shared, self.private, self.marker)
        second_private = self.root / "private-second"
        second_private.mkdir(mode=0o700)
        second = stage_read_only_cache(self.shared, second_private, self.marker)

        # A worker may modify its private upper directory. That must neither
        # alter the immutable source nor poison a later session's stage.
        (self.private / "bundle.bin").write_bytes(b"worker-local-change")
        self.assertEqual((self.shared / "bundle.bin").read_bytes(), self.content)
        self.assertEqual((second_private / "bundle.bin").read_bytes(), self.content)
        self.assertEqual(first["private_sha256"], second["private_sha256"])
        self.assertEqual(
            hashlib.sha256((self.shared / "bundle.bin").read_bytes()).hexdigest(),
            self.marker["artifacts"]["bundle.bin"],
        )

    def test_rejects_marker_mismatch_symlinks_unknown_entries_and_non_private_roots(self):
        with self.assertRaises(CacheError):
            read_private_json(self.shared / "missing.json")
        with self.assertRaises(CacheError):
            stage_read_only_cache(self.shared, self.private, {**self.marker, "source_sha": "c" * 40})
        (self.shared / "unknown").write_bytes(b"x")
        with self.assertRaises(CacheError):
            stage_read_only_cache(self.shared, self.private, self.marker)
        (self.shared / "unknown").unlink()
        (self.shared / "link").symlink_to(self.shared / "bundle.bin")
        with self.assertRaises(CacheError):
            stage_read_only_cache(self.shared, self.private, self.marker)
        self.shared.chmod(0o777)
        with self.assertRaises(CacheError):
            stage_read_only_cache(self.shared, self.private, self.marker)

    def test_copy_no_follow_rejects_symlink_and_detects_source_change(self):
        destination = self.root / "copy.bin"
        copy_no_follow(self.shared / "bundle.bin", destination)
        self.assertEqual(destination.read_bytes(), self.content)
        link = self.root / "link.bin"
        link.symlink_to(self.shared / "bundle.bin")
        with self.assertRaises(CacheError):
            copy_no_follow(link, self.root / "other.bin")

    def test_read_private_json_rejects_duplicate_keys_and_nonregular_entries(self):
        duplicate = self.root / "duplicate.json"
        duplicate.write_text('{"source_sha":"a", "source_sha":"b"}')
        duplicate.chmod(0o600)
        with self.assertRaises(CacheError):
            read_private_json(duplicate)
        directory = self.root / "directory.json"
        directory.mkdir(mode=0o700)
        with self.assertRaises(CacheError):
            read_private_json(directory)

