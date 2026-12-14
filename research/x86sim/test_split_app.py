import tempfile
import unittest
from pathlib import Path

from split_app import split
from test_verify_app import ARM64, X86_64, fat, lc_build_version, macho, make_app


class SplitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dest = self.root / "pair"
        self.arm = macho()
        self.intel = macho(X86_64)
        self.both = fat([(X86_64, self.intel), (ARM64, self.arm)])

    def make(self, fw):
        app = make_app(self.root, exe=self.both, frameworks=[("A", fw)],
                       info={"CFBundleIdentifier": "com.edufelip.meer.dev",
                             "CFBundleExecutable": "Meer"})
        (app / "main.jsbundle").write_bytes(b"js")
        return app

    def test_preserves_exact_slices_and_shared_assets(self):
        app = self.make(fat([(ARM64, self.arm), (X86_64, self.intel)], wide=True))
        split(app, self.dest)
        self.assertEqual((app / "Meer").read_bytes(), self.both)
        for arch, expected in (("arm64", self.arm), ("x86_64", self.intel)):
            dest = self.dest / arch / app.name
            for path in ("Meer", "Frameworks/A.framework/A"):
                self.assertEqual((dest / path).read_bytes(), expected)
            self.assertEqual((dest / "main.jsbundle").read_bytes(), b"js")
        with self.assertRaises(FileExistsError):
            split(app, self.dest)

    def test_unpaired_framework_rejected_before_copy(self):
        intel = macho(X86_64, [lc_build_version(1)])
        app = self.make(fat([(X86_64, intel), (ARM64, self.arm)]))
        with self.assertRaisesRegex(ValueError, "both iOS"):
            split(app, self.dest)
        self.assertFalse(self.dest.exists())

    def test_no_linked_bundle_inputs(self):
        app = self.make(self.both)
        (app / "extra").symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            split(app, self.dest)
        self.assertFalse(self.dest.exists())
