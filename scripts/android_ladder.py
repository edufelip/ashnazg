"""Offline-first Android framework compatibility ladder.

The ladder is an ordered receipt builder, not a claim that every APK can run
on every backend.  It validates real APK package/digest inputs before a runner
is called, records the first failing stage, blocks later stages, and keeps the
Meer DEV row separate from small framework fixtures.  A backend must be
explicitly supplied for execution; ``FakeBackend`` exists only for deterministic
offline contract tests and marks all evidence as synthetic.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import struct
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence


LADDER = (
    ("native", "agent-android/fixture/build/outputs/apk/debug/fixture-debug.apk"),
    ("compose", "fixtures/compose/build/outputs/apk/debug/compose-debug.apk"),
    ("react-native", "fixtures/reactnative/build/outputs/apk/debug/reactnative-debug.apk"),
    ("hermes", "artifacts/fixtures/hermes.apk"),
    ("expo", "artifacts/fixtures/expo.apk"),
    ("meer-dev", "artifacts/meer-dev.apk"),
)
JOURNEY = ("mock_login", "search", "home")
STAGES = ("views", "input", "screenshot", "bundle", "service", "journey")
EXPECTED_PACKAGES = {
    "native": "dev.ashnazg.fixture",
    "compose": "com.ashnazg.fixture.compose",
    "react-native": "com.ashnazg.fixture.reactnative",
}
MAX_APK_BYTES = 512 * 1024 * 1024
MAX_ENTRIES = 16_384
PACKAGE_RE = re.compile(rb"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,30}")


class LadderError(ValueError):
    """An APK, source identity, or ladder result is unsafe/incomplete."""


@dataclass(frozen=True)
class LadderResult:
    status: str
    observed_steps: tuple[str, ...] = ()
    first_failure: str | None = None
    evidence: Mapping[str, Any] | None = None
    stages: Mapping[str, str] | None = None


@dataclass(frozen=True)
class ProjectRunnerOptions:
    """Options shared by the existing project integration/benchmark runners."""

    root: Path = Path(".")
    test_runner: str = "integration"
    binary: Path | None = None
    agent: Path | None = None
    fixture: Path | None = None
    serial: str | None = None
    output: Path | None = None
    iterations: int = 1
    allow_execution: bool = False
    emulator: Path | None = None
    avd_template: Path | None = None
    binder_bootstrap: Path | None = None
    timeout: int = 240
    first: str = "redroid"
    suite: Path | None = None
    workers: int = 1
    strategy: str = "split"


def journey_steps() -> tuple[str, ...]:
    return JOURNEY


def _regular_file(path: Path, label: str) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise LadderError(f"{label} must be a regular file")
    return path


def sha256(apk: Path) -> str:
    """Stream one APK digest; this never runs or installs the artifact."""

    apk = _regular_file(apk, "APK")
    digest = hashlib.sha256()
    with apk.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _package_from_manifest(data: bytes, expected_package: str | None = None) -> str | None:
    match = re.search(rb"\bpackage\s*=\s*[\"']([^\"']+)", data)
    if match:
        try:
            return match.group(1).decode("utf-8")
        except UnicodeDecodeError:
            return None
    # Android's compiled AXML stores names in a bounded string pool.  Parse
    # only that pool rather than treating arbitrary binary bytes as a package;
    # this keeps package checks useful for real Gradle APKs as well as text
    # fixtures.
    strings: list[str] = []
    offset = 8 if len(data) >= 8 and data[:2] == b"\x03\x00" else 0
    while offset + 8 <= len(data):
        try:
            chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, offset)
        except struct.error:
            break
        if chunk_size < header_size or offset + chunk_size > len(data):
            break
        if chunk_type == 0x0001 and header_size >= 28 and chunk_size >= header_size:
            try:
                string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from(
                    "<IIIII", data, offset + 8
                )
            except struct.error:
                break
            if string_count <= 16_384 and header_size + 4 * string_count <= chunk_size:
                base = offset + strings_start
                utf8 = bool(flags & 0x100)
                for index in range(string_count):
                    try:
                        item_offset = struct.unpack_from("<I", data, offset + header_size + 4 * index)[0]
                        position = base + item_offset
                        if position >= offset + chunk_size:
                            continue
                        if utf8:
                            first = data[position]
                            position += 1 + (2 if first & 0x80 else 0)
                            length = data[position]
                            position += 1 + (2 if length & 0x80 else 0)
                            end = data.find(b"\x00", position, offset + chunk_size)
                            value = data[position:end if end >= 0 else position]
                            strings.append(value.decode("utf-8", errors="ignore"))
                        else:
                            length = struct.unpack_from("<H", data, position)[0]
                            position += 2
                            if length & 0x8000:
                                length = ((length & 0x7FFF) << 16) | struct.unpack_from("<H", data, position)[0]
                                position += 2
                            value = data[position : position + 2 * length]
                            strings.append(value.decode("utf-16le", errors="ignore"))
                    except (IndexError, struct.error):
                        continue
        offset += chunk_size
    if expected_package:
        if expected_package in strings or expected_package.encode("utf-16le") in data:
            return expected_package
    for candidate in strings:
        if candidate.count(".") >= 1 and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+", candidate
        ):
            if candidate not in {"android", "androidx"} and not candidate.startswith(
                ("android.", "androidx.", "http:", "https:", "com.android.")
            ):
                return candidate
    for candidate in PACKAGE_RE.findall(data):
        try:
            value = candidate.decode("ascii")
        except UnicodeDecodeError:
            continue
        if value.count(".") >= 1 and value not in {"android", "androidx"}:
            return value
    return None


def apk_identity(apk: Path, *, expected_package: str | None = None) -> dict[str, object]:
    """Check a real APK ZIP and return package/digest facts for a row."""

    apk = _regular_file(apk, "APK")
    size = apk.stat().st_size
    if size <= 0 or size > MAX_APK_BYTES:
        raise LadderError("APK exceeds the offline inspection bound")
    manifest: bytes | None = None
    entries = 0
    try:
        with zipfile.ZipFile(apk) as archive:
            infos = archive.infolist()
            entries = len(infos)
            if not infos or entries > MAX_ENTRIES:
                raise LadderError("invalid APK entry count")
            names: set[str] = set()
            for info in infos:
                parts = info.filename.split("/")
                if not info.filename or info.filename.startswith("/") or any(
                    part in {"", ".", ".."} for part in parts
                ):
                    raise LadderError("APK contains an unsafe member")
                if info.filename in names:
                    raise LadderError("duplicate APK member")
                names.add(info.filename)
                if info.filename == "AndroidManifest.xml":
                    if info.file_size > 2 * 1024 * 1024:
                        raise LadderError("manifest exceeds inspection bound")
                    manifest = archive.read(info)
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, LadderError):
            raise
        raise LadderError("cannot read APK ZIP") from exc
    if manifest is None:
        raise LadderError("APK has no AndroidManifest.xml")
    package = _package_from_manifest(manifest, expected_package)
    if expected_package is not None and package != expected_package:
        raise LadderError("APK package does not match the ladder row")
    return {
        "path": str(apk.resolve()),
        "bytes": size,
        "sha256": sha256(apk),
        "package": package,
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        "entry_count": entries,
    }


def resolve_ladder(
    root: Path | str,
    entries: Sequence[tuple[str, str]] = LADDER,
    *,
    meer_apk: Path | None = None,
) -> tuple[tuple[str, Path], ...]:
    """Resolve relative paths and keep missing optional rows visible.

    An explicitly supplied Meer path is a run-plan input and is rejected when
    missing.  Default artifact paths remain blocked rows so the report shows
    exactly which fixture was unavailable.
    """

    root = Path(root).resolve()
    resolved: list[tuple[str, Path]] = []
    for framework, raw in entries:
        path = Path(meer_apk).resolve() if framework == "meer-dev" and meer_apk is not None else (root / raw).resolve()
        if framework == "meer-dev" and meer_apk is not None and not path.is_file():
            raise FileNotFoundError(f"Meer DEV APK does not exist: {path}")
        resolved.append((framework, path))
    return tuple(resolved)


def _source_digest(root: Path) -> str:
    """Hash source content for the Meer before/after mutation guard."""

    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise LadderError("source root must be a regular directory")
    digest = hashlib.sha256()
    ignored = {".git", ".gradle", "node_modules", "build", ".next", "target"}
    files: list[Path] = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if name not in ignored)
        for name in sorted(names):
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            files.append(path)
    for path in sorted(files):
        relative = path.relative_to(root).as_posix().encode()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _normalize_result(value: Any) -> LadderResult:
    if isinstance(value, LadderResult):
        return value
    if isinstance(value, Mapping):
        return LadderResult(
            str(value.get("status", "blocked")),
            tuple(value.get("observed_steps", value.get("journey", ())) or ()),
            value.get("first_failure"),
            value.get("evidence", {}),
            value.get("stages"),
        )
    status = getattr(value, "status", None)
    if status is not None:
        return LadderResult(
            str(status),
            tuple(getattr(value, "observed_steps", ()) or ()),
            getattr(value, "first_failure", None),
            getattr(value, "evidence", {}) or {},
            getattr(value, "stages", None),
        )
    raise LadderError("backend returned an invalid ladder result")


def _stages(result: LadderResult) -> tuple[dict[str, str], str | None]:
    statuses = {stage: "blocked" for stage in STAGES}
    if result.stages:
        for stage, status in result.stages.items():
            if stage in statuses and status in {"passed", "failed", "blocked"}:
                statuses[stage] = status
    elif result.first_failure:
        failure = result.first_failure
        if failure in statuses:
            for stage in STAGES[: STAGES.index(failure)]:
                statuses[stage] = "passed"
            statuses[failure] = "failed" if result.status == "failed" else "blocked"
        else:
            statuses[STAGES[0]] = "failed" if result.status == "failed" else "blocked"
            failure = STAGES[0]
    elif result.status == "passed":
        statuses = {stage: "passed" for stage in STAGES}
    else:
        failure = result.first_failure or "backend"
        if failure in statuses:
            for stage in STAGES[: STAGES.index(failure)]:
                statuses[stage] = "passed"
            statuses[failure] = "failed" if result.status == "failed" else "blocked"
        else:
            statuses[STAGES[0]] = "failed" if result.status == "failed" else "blocked"
            failure = STAGES[0]
    first_failure = next((stage for stage in STAGES if statuses[stage] in {"failed", "blocked"}), None)
    if first_failure:
        for stage in STAGES[STAGES.index(first_failure) + 1 :]:
            statuses[stage] = "blocked"
    return statuses, first_failure


class FakeBackend:
    """Offline contract backend; never represents live capability evidence."""

    backend_id = "fake"
    mode = "synthetic"

    def run(self, framework: str, apk: Path, *, identity: dict[str, object], **_: object) -> LadderResult:
        return LadderResult(
            "passed",
            JOURNEY,
            evidence={
                "backend": self.backend_id,
                "mode": self.mode,
                "execution": "offline synthetic",
                "package": identity.get("package"),
                "apk_sha256": identity.get("sha256"),
            },
        )


def _backend_run(
    backend: Any,
    framework: str,
    apk: Path,
    identity: dict[str, object],
    *,
    runner_options: ProjectRunnerOptions | None,
) -> LadderResult:
    if hasattr(backend, "run"):
        return _normalize_result(
            backend.run(framework, apk, identity=identity, runner_options=runner_options)
        )
    if hasattr(backend, "run_row"):
        return _normalize_result(
            backend.run_row(framework, apk, identity=identity, runner_options=runner_options)
        )
    if callable(backend):
        return _normalize_result(backend(framework, apk, identity))
    raise LadderError("backend does not expose run or run_row")


def row_for(name: str, apk: Path, result: LadderResult | Mapping[str, Any] | Any) -> dict[str, object]:
    """Render one stable row from a backend result, including its digest."""

    result = _normalize_result(result)
    evidence = dict(result.evidence or {})
    digest = None
    apk_path = str(Path(apk).resolve())
    try:
        digest = sha256(Path(apk))
    except (OSError, LadderError):
        pass
    statuses, first_failure = _stages(result)
    return {
        "framework": name,
        "apk": apk_path,
        "apk_sha256": digest or evidence.get("apk_sha256"),
        "package": evidence.get("package"),
        "workload_id": evidence.get("workload_id"),
        "host_id": evidence.get("host_id"),
        # Keep every receipt boundary explicit.  A backend that cannot observe
        # one of these facts reports null/unknown rather than silently turning
        # synthetic evidence into a live compatibility claim.
        "version": evidence.get("version"),
        "backend": evidence.get("backend"),
        "backend_version": evidence.get("backend_version"),
        "install": evidence.get("install"),
        "launch": evidence.get("launch"),
        "snapshot_ids": evidence.get("snapshot_ids", []),
        "screenshots": evidence.get("screenshots", []),
        "logs": evidence.get("logs", []),
        "cleanup": evidence.get("cleanup"),
        "status": result.status if result.status in {"passed", "blocked", "failed"} else "blocked",
        "journey": list(result.observed_steps),
        "first_failure": first_failure,
        "stages": statuses,
        "evidence": evidence,
    }


def project_runner_command(
    options: ProjectRunnerOptions,
    *,
    framework: str,
    apk: Path,
) -> list[str]:
    """Build commands for the repository's existing test-runner entry points.

    This function only constructs argv.  The ladder never dispatches it unless
    a caller supplies an execution-enabled backend and explicit approval.
    """

    root = Path(options.root).resolve()
    script_root = root / "scripts"
    output = options.output or (root / "artifacts" / "android-ladder" / framework)
    if options.test_runner == "integration":
        command = [sys.executable, str(script_root / "integration.py"), "--root", str(root), "--output", str(output)]
        if framework in {"compose", "react-native"}:
            command.append("--framework-fixtures")
        return command
    if options.test_runner == "benchmark":
        required = {
            "binary": options.binary,
            "agent": options.agent,
            "fixture": options.fixture or apk,
            "emulator": options.emulator,
            "avd_template": options.avd_template,
            "binder_bootstrap": options.binder_bootstrap,
        }
        missing = [key for key, value in required.items() if value is None]
        if missing:
            raise LadderError("benchmark runner requires " + ", ".join(missing))
        command = [
            sys.executable,
            str(script_root / "agent_session_benchmark.py"),
            "pair",
            "--binary",
            str(options.binary),
            "--agent",
            str(options.agent),
            "--fixture",
            str(options.fixture or apk),
            "--output",
            str(output),
            "--pairs",
            str(options.iterations),
            "--first",
            options.first,
            "--timeout",
            str(options.timeout),
            "--emulator",
            str(options.emulator),
            "--avd-template",
            str(options.avd_template),
            "--binder-bootstrap",
            str(options.binder_bootstrap),
        ]
        return command
    if options.test_runner == "suite":
        if options.binary is None or options.suite is None:
            raise LadderError("suite runner requires --binary and --suite")
        if options.workers < 1 or options.strategy not in {"split", "repeat"}:
            raise LadderError("suite runner requires valid workers and strategy")
        return [
            str(options.binary),
            "test",
            str(options.suite),
            "--workers",
            str(options.workers),
            f"--{options.strategy}",
            "--plan",
        ]
    raise LadderError("unknown project test runner")


def run_ladder(
    entries: Sequence[tuple[str, str]] = LADDER,
    *,
    backend: Any | None = None,
    root: Path | str = ".",
    meer_apk: Path | None = None,
    output_dir: Path | None = None,
    source_root: Path | None = None,
    runner_options: ProjectRunnerOptions | None = None,
    host: dict[str, object] | None = None,
    workload_id: str = "android-framework-ladder",
) -> dict[str, object]:
    """Run the ladder through an explicit backend or retain blocked rows."""

    started = time.monotonic_ns()
    root = Path(root).resolve()
    receipt: dict[str, object] = {
        "schema_version": 1,
        "status": "blocked",
        "execution": "synthetic" if isinstance(backend, FakeBackend) else ("backend" if backend else "offline"),
        "workload_id": workload_id,
        "frameworks": [name for name, _ in entries],
        "journey": list(JOURNEY),
        "host": host
        or {
            "host_id": platform.node() or "unknown-host",
            "os": platform.platform(),
            "cpu": platform.machine(),
        },
        "source_before": None,
        "source_after": None,
        "source_mutated": False,
        "rows": [],
        "errors": [],
    }
    try:
        if source_root is not None:
            receipt["source_before"] = _source_digest(Path(source_root))
        resolved = resolve_ladder(root, entries, meer_apk=meer_apk)
        rows: list[dict[str, object]] = []
        for framework, apk in resolved:
            expected = EXPECTED_PACKAGES.get(framework)
            if not apk.is_file():
                rows.append(
                    row_for(
                        framework,
                        apk,
                        LadderResult("blocked", (), "input", {"reason": "fixture APK unavailable", "mode": "offline"}),
                    )
                )
                continue
            try:
                identity = apk_identity(apk, expected_package=expected)
            except LadderError as exc:
                rows.append(row_for(framework, apk, LadderResult("blocked", (), "input", {"reason": str(exc)})))
                continue
            if backend is None:
                result = LadderResult("blocked", (), "views", {"reason": "no backend supplied", "mode": "offline"})
            else:
                try:
                    result = _backend_run(
                        backend,
                        framework,
                        apk,
                        identity,
                        runner_options=runner_options,
                    )
                except (LadderError, OSError, subprocess.SubprocessError, TypeError, ValueError) as exc:
                    result = LadderResult("blocked", (), "views", {"reason": type(exc).__name__})
            evidence = dict(result.evidence or {})
            evidence.setdefault("package", identity["package"])
            evidence.setdefault("apk_sha256", identity["sha256"])
            evidence.setdefault("backend", getattr(backend, "backend_id", None))
            evidence.setdefault("mode", getattr(backend, "mode", "unavailable"))
            result = LadderResult(result.status, result.observed_steps, result.first_failure, evidence, result.stages)
            rows.append(row_for(framework, apk, result))
        receipt["rows"] = rows
        if source_root is not None:
            receipt["source_after"] = _source_digest(Path(source_root))
            receipt["source_mutated"] = receipt["source_before"] != receipt["source_after"]
            if receipt["source_mutated"]:
                # Never credit a product row from a source checkout that changed
                # during the run.  Keep the mutation diagnostic in the receipt.
                for row in rows:
                    if row["framework"] == "meer-dev":
                        row["status"] = "blocked"
                        row["first_failure"] = "source_integrity"
                        row["errors"] = ["Meer source checkout changed during ladder"]
                receipt["errors"] = ["source checkout changed during ladder"]
        statuses = {row["status"] for row in rows}
        receipt["status"] = (
            "passed"
            if rows and statuses == {"passed"}
            else ("failed" if "failed" in statuses else "blocked")
        )
    except LadderError as exc:
        receipt["errors"] = [str(exc)]
    finally:
        receipt["elapsed_ms"] = round((time.monotonic_ns() - started) / 1_000_000, 3)
        if output_dir is not None:
            output = Path(output_dir)
            if output.exists() and output.is_symlink():
                raise LadderError("ladder output must not be a symlink")
            output.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = output / ".ladder.json.tmp"
            temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            temporary.replace(output / "ladder.json")
            os.chmod(output / "ladder.json", 0o600)
    return receipt


def _paired_value(row: Mapping[str, object], key: str) -> object:
    if key in row:
        return row[key]
    evidence = row.get("evidence")
    return evidence.get(key) if isinstance(evidence, Mapping) else None


def _find_digest(value: object, names: set[str]) -> str | None:
    """Find an artifact digest in benchmark/suite receipt shapes."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key) in names and isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item):
                return item
            if str(key) == "fixture":
                if isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item):
                    return item
                if isinstance(item, Mapping):
                    digest = item.get("sha256")
                    if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                        return digest
            found = _find_digest(item, names)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _find_digest(item, names)
            if found:
                return found
    return None


def bridge_runner_receipt(
    framework: str,
    apk: Path,
    runner_receipt: Mapping[str, object],
    *,
    host_id: str,
    workload_id: str,
    backend_id: str,
    backend_version: str | None = None,
) -> dict[str, object]:
    """Adapt an existing integration/benchmark/suite receipt into one row.

    The adapter checks the actual APK digest against common project receipt
    locations (`manifest.artifacts.fixture`, `inputs.fixture`, or an explicit
    `apk_sha256`).  Missing digest evidence blocks the row instead of allowing
    an otherwise green runner summary to stand in for the selected artifact.
    """

    expected = EXPECTED_PACKAGES.get(framework)
    identity = apk_identity(apk, expected_package=expected)
    supplied = _find_digest(runner_receipt, {"apk_sha256", "fixture_sha256"})
    evidence: dict[str, object] = {
        "backend": backend_id,
        "backend_version": backend_version,
        "host_id": host_id,
        "workload_id": workload_id,
        "package": identity["package"],
        "apk_sha256": identity["sha256"],
        "runner_status": runner_receipt.get("status"),
        "runner_receipt": runner_receipt,
    }
    if supplied != identity["sha256"]:
        return row_for(
            framework,
            apk,
            LadderResult(
                "blocked",
                (),
                "input",
                {**evidence, "reason": "runner receipt APK digest is missing or mismatched"},
            ),
        )
    status = runner_receipt.get("status")
    if status not in {"passed", "success", "qualified"}:
        return row_for(
            framework,
            apk,
            LadderResult(
                "blocked" if status in {"blocked", "unsupported", None} else "failed",
                tuple(runner_receipt.get("journey", ()) or ()),
                str(runner_receipt.get("first_failure") or "backend"),
                evidence,
            ),
        )
    return row_for(
        framework,
        apk,
        LadderResult(
            "passed",
            tuple(runner_receipt.get("journey", ()) or ()),
            evidence=evidence,
            stages=(
                runner_receipt.get("stages")
                if isinstance(runner_receipt.get("stages"), Mapping)
                else None
            ),
        ),
    )


bridge_benchmark_receipt = bridge_runner_receipt
bridge_suite_receipt = bridge_runner_receipt


def pair_evidence(
    reference: Mapping[str, object],
    candidate: Mapping[str, object],
    *,
    workload_id: str | None = None,
) -> dict[str, object]:
    """Bridge a fast/reference row without allowing mismatched APKs to compare."""

    checks = {
        "workload_id": workload_id or reference.get("workload_id"),
        "candidate_workload_id": candidate.get("workload_id"),
        "apk_sha256": _paired_value(reference, "apk_sha256"),
        "candidate_apk_sha256": _paired_value(candidate, "apk_sha256"),
        "package": _paired_value(reference, "package"),
        "candidate_package": _paired_value(candidate, "package"),
        "host_id": _paired_value(reference, "host_id"),
        "candidate_host_id": _paired_value(candidate, "host_id"),
    }
    reasons = []
    for left, right, reason in (
        ("workload_id", "candidate_workload_id", "workload identity differs"),
        ("apk_sha256", "candidate_apk_sha256", "APK digest differs or is missing"),
        ("package", "candidate_package", "package differs or is missing"),
        ("host_id", "candidate_host_id", "host identity differs or is missing"),
    ):
        if not checks[left] or checks[left] != checks[right]:
            reasons.append(reason)
    eligible = not reasons and reference.get("status") == "passed" and candidate.get("status") == "passed"
    return {
        "schema_version": 1,
        "status": "paired" if eligible else "blocked",
        "eligible": eligible,
        "reasons": reasons,
        "comparison": "matched reference and ladder evidence" if eligible else "not comparable",
        "workload_id": checks["workload_id"],
        "apk_sha256": checks["apk_sha256"],
        "package": checks["package"],
    }


bridge_paired_evidence = pair_evidence
build_paired_evidence = pair_evidence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--meer-apk", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runner", choices=("integration", "benchmark", "suite"), default="integration")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--agent", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--serial")
    parser.add_argument("--iterations", type=int, default=1)
    parser.add_argument("--emulator", type=Path)
    parser.add_argument("--avd-template", type=Path)
    parser.add_argument("--binder-bootstrap", type=Path)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--first", choices=("redroid", "avd"), default="redroid")
    parser.add_argument("--suite", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--strategy", choices=("split", "repeat"), default="split")
    parser.add_argument("--allow-execution", action="store_true")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = ProjectRunnerOptions(
        root=args.root,
        test_runner=args.runner,
        binary=args.binary,
        agent=args.agent,
        fixture=args.fixture,
        serial=args.serial,
        output=args.output,
        iterations=args.iterations,
        allow_execution=args.allow_execution,
        emulator=args.emulator,
        avd_template=args.avd_template,
        binder_bootstrap=args.binder_bootstrap,
        timeout=args.timeout,
        first=args.first,
        suite=args.suite,
        workers=args.workers,
        strategy=args.strategy,
    )
    backend = None
    # CLI defaults to an offline report.  A real backend is intentionally not
    # guessed from the machine because that could take over a foreign device.
    receipt = run_ladder(
        backend=backend,
        root=args.root,
        meer_apk=args.meer_apk,
        output_dir=args.output,
        runner_options=options,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
