import hashlib
import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.package_release import IOS_FIXTURE_FILES, package_release


def populate_ios_fixture(root: Path) -> Path:
    for rel in IOS_FIXTURE_FILES:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"// fixture {rel}\n".encode())
    return root


class ReleaseNotesTests(unittest.TestCase):
    def test_setup_and_release_body_use_the_same_versioned_notes(self):
        repo = Path(__file__).resolve().parents[1]
        workflow = (repo / ".github/workflows/release.yml").read_text()
        version = re.search(r'^version = "([^"]+)"$', (repo / "Cargo.toml").read_text(), re.M)[1]
        notes = ".github/release-notes.md.in"
        self.assertIn(f"      - {notes}\n", workflow)
        for flag in ("--notes-file", "--setup-file"):
            self.assertEqual(re.findall(rf"{flag} (\S+)", workflow), [notes])
        self.assertIn(f"releases/download/v{version}/ashnazg-v{version}-macos-aarch64.zip",
                      (repo / notes).read_text())

    def test_public_install_commands_target_published_host_archives(self):
        # Update the pin only after both host archives have been published and checked.
        guide = (Path(__file__).resolve().parents[1] / "docs/releases.md").read_text()
        downloads = set(re.findall(r"https://github.com/edufelip/ashnazg/releases/download/([^\s)]+)", guide))
        self.assertEqual(downloads, {
            "v0.3.1/SHA256SUMS",
            "v0.3.1/ashnazg-v0.3.1-linux-x86_64.zip",
            "v0.3.1/ashnazg-v0.3.1-macos-aarch64.zip",
        })

    def test_links_work_outside_the_docs_directory(self):
        # The ZIP setup file and the GitHub release body both need absolute links.
        repo = Path(__file__).resolve().parents[1]
        version = re.search(r'^version = "([^"]+)"$', (repo / "Cargo.toml").read_text(), re.M)[1]
        targets = []
        for path in ("docs/releases.md", ".github/release-notes.md.in"):
            links = re.findall(r"\]\(([^)\s]+)\)", (repo / path).read_text())
            self.assertTrue(links, path)
            targets.extend(links)
        self.assertEqual([t for t in targets if not t.startswith(("https://", "#"))], [])

        prefix = "https://github.com/edufelip/ashnazg/blob/"
        for target in targets:
            if not target.startswith(prefix):
                continue
            ref, _, path = target.removeprefix(prefix).partition("/")
            path, _, anchor = path.partition("#")
            with self.subTest(target=target):
                self.assertIn(ref, {"main", f"v{version}"})
                self.assertTrue((repo / path).is_file())
                if anchor:
                    headings = re.findall(r"^#+ (.+)$", (repo / path).read_text(), re.M)
                    slugs = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
                    self.assertIn(anchor, slugs)


class PackageReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inputs = {}
        for name, content in {
            "host": b"host executable",
            "helper": b"signed vm helper executable",
            "agent": b"agent instrumentation apk",
            "fixture": b"fixture apk",
            "license": b"MIT license",
            "setup": b"Install instructions",
            "notices": b"Dependency original notice texts",
        }.items():
            path = self.root / name
            path.write_bytes(content)
            if name in {"host", "helper"}:
                path.chmod(0o755)
            self.inputs[name] = path
        self.inputs["ios_fixture"] = populate_ios_fixture(self.root / "ios-fixture")

    def tearDown(self):
        self.temp.cleanup()

    def build(self, **overrides):
        values = {**self.inputs, **overrides}
        platform = values.get("platform", "linux-x86_64")
        helper = overrides.get("helper", self.inputs["helper"] if platform == "macos-aarch64" else None)
        ios_fixture_dir = overrides.get(
            "ios_fixture_dir",
            self.inputs["ios_fixture"] if platform.startswith("macos-") else None,
        )
        return package_release(
            version="0.4.0",
            source_sha="a" * 40,
            platform=platform,
            output=self.root / "release.zip",
            host_binary=values["host"],
            vm_helper=helper,
            ios_fixture_dir=ios_fixture_dir,
            agent_apk=values["agent"],
            fixture_apk=values["fixture"],
            license_file=values["license"],
            setup_file=values["setup"],
            third_party_notices=values["notices"],
        )

    def test_missing_input_is_rejected_before_archive_creation(self):
        with self.assertRaisesRegex(FileNotFoundError, "agent"):
            self.build(agent=self.root / "missing.apk")
        self.assertFalse((self.root / "release.zip").exists())

    def test_archive_has_safe_paths_only_required_files_and_provenance_checksums(self):
        archive_path = self.build()
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            self.assertEqual(names, sorted(names))
            self.assertEqual(
                set(names),
                {
                    "LICENSE",
                    "README-SETUP.md",
                    "THIRD-PARTY-NOTICES.tar.xz",
                    "bin/ashnazg",
                    "android/agent-instrumentation.apk",
                    "android/fixture-instrumentation.apk",
                    "manifest.json",
                    "SHA256SUMS",
                },
            )
            self.assertFalse(any(name.startswith("/") or ".." in Path(name).parts for name in names))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["version"], "0.4.0")
            self.assertEqual(manifest["source_sha"], "a" * 40)
            self.assertEqual(manifest["platform"], "linux-x86_64")
            payloads = manifest["files"]
            self.assertEqual(set(payloads), set(names) - {"manifest.json", "SHA256SUMS"})
            for name, metadata in payloads.items():
                self.assertEqual(metadata["sha256"], hashlib.sha256(archive.read(name)).hexdigest())
            checksums = archive.read("SHA256SUMS").decode()
            for name in payloads:
                self.assertIn(f"  {name}\n", checksums)
            checksum_entries = {
                name: digest
                for digest, name in (line.split("  ", 1) for line in checksums.splitlines())
            }
            self.assertEqual(set(checksum_entries), set(names) - {"SHA256SUMS"})
            for name, digest in checksum_entries.items():
                self.assertEqual(digest, hashlib.sha256(archive.read(name)).hexdigest())
            self.assertNotIn("fixture-debug.apk", names)

    def test_same_inputs_produce_byte_identical_archives(self):
        first = self.build().read_bytes()
        second = self.build().read_bytes()
        self.assertEqual(first, second)

    def test_rejects_version_or_source_metadata_that_could_not_be_trusted(self):
        with self.assertRaisesRegex(ValueError, "version"):
            package_release(version="0.1.0", source_sha="a" * 40, platform="linux-x86_64",
                            output=self.root / "other.zip", host_binary=self.inputs["host"],
                            agent_apk=self.inputs["agent"], fixture_apk=self.inputs["fixture"],
                            license_file=self.inputs["license"], setup_file=self.inputs["setup"], third_party_notices=self.inputs["notices"])
        with self.assertRaisesRegex(ValueError, "source"):
            package_release(version="0.4.0", source_sha="not-a-sha", platform="linux-x86_64",
                            output=self.root / "other.zip", host_binary=self.inputs["host"],
                            vm_helper=None,
                            agent_apk=self.inputs["agent"], fixture_apk=self.inputs["fixture"],
                            license_file=self.inputs["license"], setup_file=self.inputs["setup"], third_party_notices=self.inputs["notices"])

    def test_linux_package_rejects_vm_helper(self):
        for platform in ("linux-x86_64", "linux-aarch64"):
            with self.subTest(platform=platform), self.assertRaisesRegex(ValueError, "Linux.*helper"):
                self.build(platform=platform, helper=self.inputs["helper"])

    def test_rejects_unsupported_platform_roles(self):
        with self.assertRaisesRegex(ValueError, "platform"):
            self.build(platform="freebsd-aarch64")
        with self.assertRaisesRegex(ValueError, "macos-aarch64"):
            self.build(platform="macos-x86_64", helper=self.inputs["helper"])

    def test_macos_arm_package_requires_and_includes_helper_and_ios_fixture(self):
        with self.assertRaisesRegex(ValueError, "require.*helper"):
            self.build(platform="macos-aarch64", helper=None)
        with self.assertRaisesRegex(ValueError, "require.*iOS fixture"):
            self.build(platform="macos-aarch64", ios_fixture_dir=None)

        archive_path = self.build(platform="macos-aarch64")
        first_bytes = archive_path.read_bytes()
        self.assertEqual(self.build(platform="macos-aarch64").read_bytes(), first_bytes)
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            self.assertEqual(names, sorted(names))
            self.assertIn("bin/ashnazg-vm", names)
            self.assertEqual(archive.read("bin/ashnazg-vm"), self.inputs["helper"].read_bytes())
            helper_info = archive.getinfo("bin/ashnazg-vm")
            self.assertEqual((helper_info.external_attr >> 16) & 0o777, 0o755)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertIn("bin/ashnazg-vm", manifest["files"])
            self.assertEqual(
                manifest["files"]["bin/ashnazg-vm"]["sha256"],
                hashlib.sha256(self.inputs["helper"].read_bytes()).hexdigest(),
            )
            helper_digest = hashlib.sha256(archive.read("bin/ashnazg-vm")).hexdigest()
            checksums = archive.read("SHA256SUMS").decode()
            self.assertIn(f"{helper_digest}  bin/ashnazg-vm\n", checksums)
            for rel in IOS_FIXTURE_FILES:
                member = f"platform/ios/{rel}"
                expected = (self.inputs["ios_fixture"] / rel).read_bytes()
                self.assertIn(member, names)
                self.assertEqual(archive.read(member), expected)
                member_info = archive.getinfo(member)
                self.assertEqual((member_info.external_attr >> 16) & 0o777, 0o644)
                digest = hashlib.sha256(expected).hexdigest()
                self.assertEqual(manifest["files"][member]["sha256"], digest)
                self.assertIn(f"{digest}  {member}\n", checksums)

    def test_macos_rejects_missing_or_unexpected_ios_fixture_files(self):
        broken = populate_ios_fixture(self.root / "ios-broken")
        (broken / "UITests/SimulatorProbeTests.swift").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "SimulatorProbeTests.swift"):
            self.build(platform="macos-aarch64", ios_fixture_dir=broken)

        unexpected = populate_ios_fixture(self.root / "ios-unexpected")
        (unexpected / "UITests/Extra.swift").write_bytes(b"// extra\n")
        with self.assertRaisesRegex(ValueError, "unexpected iOS fixture source file"):
            self.build(platform="macos-aarch64", ios_fixture_dir=unexpected)

    def test_linux_package_rejects_ios_fixture_dir(self):
        with self.assertRaisesRegex(ValueError, "Linux.*iOS fixture"):
            self.build(platform="linux-x86_64", ios_fixture_dir=self.inputs["ios_fixture"])

    def test_macos_arm_rejects_non_file_or_non_executable_helper(self):
        directory = self.root / "helper-directory"
        directory.mkdir()
        with self.assertRaises(FileNotFoundError):
            self.build(platform="macos-aarch64", helper=directory)

        non_executable = self.root / "not-executable"
        non_executable.write_bytes(b"signed helper")
        non_executable.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "executable"):
            self.build(platform="macos-aarch64", helper=non_executable)

    def test_linux_archive_is_deterministic_and_does_not_contain_macos_assets(self):
        first = self.build().read_bytes()
        second = self.build().read_bytes()
        self.assertEqual(first, second)
        with zipfile.ZipFile(self.root / "release.zip") as archive:
            names = archive.namelist()
            self.assertNotIn("bin/ashnazg-vm", names)
            self.assertFalse(any(name.startswith("platform/ios/") for name in names))


if __name__ == "__main__":
    unittest.main()
