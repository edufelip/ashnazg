"""Run the pinned aglose APKSim trial as an isolated research experiment.

The aglose JVM project is deliberately *not* an Ashnazg backend.  This module
does two things that are useful even when the project is unavailable: it freezes
the experiment identity and it produces an evidence-safe blocked receipt.  A
real JVM command is only dispatched when the caller supplies ``allow_execution``
and an explicit source and fixture.  Tests inject a runner function; that is an
offline synthetic run and is labelled as such in the receipt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


SOURCE_COMMIT = "ecef6887e70aec5956236e31c6fa78b61a5208f5"
BACKEND = "aglose-apksim"
MAX_APK_BYTES = 512 * 1024 * 1024
MAX_ENTRIES = 16_384
MAX_OUTPUT_BYTES = 256 * 1024
PACKAGE_RE = re.compile(rb"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,30}")


class AgloseExperimentError(ValueError):
    """The isolated experiment input or evidence is not safe to use."""


Runner = Callable[[Sequence[str]], Any]


def experiment_descriptor() -> dict[str, object]:
    """Return the immutable descriptor used at every report boundary."""

    return {
        "backend": BACKEND,
        "source_commit": SOURCE_COMMIT,
        "production_route": False,
        "purpose": "research",
    }


def _bounded_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value)[:MAX_OUTPUT_BYTES]


def _regular_file(path: Path, label: str) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise AgloseExperimentError(f"{label} must be a regular file")
    return path


def _regular_directory(path: Path, label: str) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_dir():
        raise AgloseExperimentError(f"{label} must be a regular directory")
    return path


def _safe_member(name: str) -> None:
    parts = name.split("/")
    if not name or name.startswith("/") or any(part in {"", ".", ".."} for part in parts):
        raise AgloseExperimentError("APK contains an unsafe member")


def _package_from_manifest(data: bytes, expected_package: str | None = None) -> str | None:
    # Text manifests are convenient for unit fixtures.  A binary Android
    # manifest still keeps the package in the string pool, so the bounded ASCII
    # scan finds normal Java package names without parsing arbitrary resources.
    match = re.search(rb"\bpackage\s*=\s*[\"']([^\"']+)", data)
    if match:
        try:
            return match.group(1).decode("utf-8")
        except UnicodeDecodeError:
            return None
    strings: list[str] = []
    # Compiled Android manifests use a UTF-16 string pool.  Parse just that
    # bounded pool so real Gradle APKs receive the same package check as text
    # fixtures; no resources are extracted or executed.
    offset = 8 if len(data) >= 8 and data[:2] == b"\x03\x00" else 0
    while offset + 8 <= len(data):
        try:
            chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", data, offset)
        except struct.error:
            break
        if chunk_size < header_size or offset + chunk_size > len(data):
            break
        if chunk_type == 0x0001 and header_size >= 28:
            try:
                string_count, _styles, flags, strings_start, _styles_start = struct.unpack_from(
                    "<IIIII", data, offset + 8
                )
            except struct.error:
                break
            if string_count <= 16_384 and header_size + 4 * string_count <= chunk_size:
                base = offset + strings_start
                utf8 = bool(flags & 0x100)
                for index in range(string_count):
                    try:
                        relative = struct.unpack_from("<I", data, offset + header_size + 4 * index)[0]
                        position = base + relative
                        if position >= offset + chunk_size:
                            continue
                        if utf8:
                            first = data[position]
                            position += 1 + (2 if first & 0x80 else 0)
                            length = data[position]
                            position += 1 + (2 if length & 0x80 else 0)
                            end = data.find(b"\x00", position, offset + chunk_size)
                            strings.append(
                                data[position : end if end >= 0 else position].decode("utf-8", errors="ignore")
                            )
                        else:
                            length = struct.unpack_from("<H", data, position)[0]
                            position += 2
                            if length & 0x8000:
                                length = ((length & 0x7FFF) << 16) | struct.unpack_from("<H", data, position)[0]
                                position += 2
                            strings.append(data[position : position + 2 * length].decode("utf-16le", errors="ignore"))
                    except (IndexError, struct.error):
                        continue
        offset += chunk_size
    if expected_package and (expected_package in strings or expected_package.encode("utf-16le") in data):
        return expected_package
    candidates = strings + [item.decode("ascii") for item in PACKAGE_RE.findall(data)]
    # Prefer a package-like value over common Android manifest/resource names.
    ignored = {"android", "androidx", "com.android", "org.jetbrains"}
    for candidate in candidates:
        if (
            candidate not in ignored
            and candidate.count(".") >= 1
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+", candidate)
            and not candidate.startswith(("android.", "androidx.", "com.android.", "http:", "https:"))
        ):
            return candidate
    return None


def fixture_identity(apk: Path, expected_package: str | None = None) -> dict[str, object]:
    """Inspect one APK without extracting or executing it.

    The digest is streamed from the file.  ZIP members and the manifest are
    bounded, duplicate/unsafe entries are rejected, and an optional expected
    package is checked before a command can be dispatched.
    """

    apk = _regular_file(apk, "fixture APK")
    size = apk.stat().st_size
    if size <= 0 or size > MAX_APK_BYTES:
        raise AgloseExperimentError("fixture APK exceeds the offline inspection bound")
    digest = hashlib.sha256()
    with apk.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    try:
        with zipfile.ZipFile(apk) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_ENTRIES:
                raise AgloseExperimentError("invalid APK entry count")
            names: set[str] = set()
            manifest: bytes | None = None
            for info in infos:
                _safe_member(info.filename)
                if info.filename in names:
                    raise AgloseExperimentError("duplicate APK member")
                names.add(info.filename)
                if info.filename == "AndroidManifest.xml":
                    if info.file_size > 2 * 1024 * 1024:
                        raise AgloseExperimentError("manifest exceeds inspection bound")
                    manifest = archive.read(info)
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, AgloseExperimentError):
            raise
        raise AgloseExperimentError("cannot read fixture APK") from exc
    if manifest is None:
        raise AgloseExperimentError("fixture APK has no AndroidManifest.xml")
    package = _package_from_manifest(manifest, expected_package)
    if expected_package and package != expected_package:
        raise AgloseExperimentError("fixture package does not match the selected workload")
    return {
        "path": str(apk.resolve()),
        "bytes": size,
        "sha256": digest.hexdigest(),
        "package": package,
        "expected_package": expected_package,
    }


def host_identity(overrides: dict[str, Any] | None = None) -> dict[str, object]:
    """Return stable, non-secret host facts shared by paired arms."""

    identity: dict[str, object] = {
        "host_id": os.environ.get("ASHNAZG_HOST_ID") or platform.node() or "unknown-host",
        "os": platform.platform(),
        "cpu": platform.machine(),
        "jvm": None,
        "android_api": None,
    }
    if overrides:
        for key in ("host_id", "os", "cpu", "jvm", "android_api"):
            if key in overrides:
                identity[key] = overrides[key]
    return identity


def source_identity(source: Path) -> dict[str, object]:
    """Read the local source revision; no fetch or checkout is attempted."""

    source = _regular_directory(source, "aglose source")
    try:
        result = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        status = subprocess.run(
            ["git", "-C", str(source), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AgloseExperimentError("cannot read aglose source revision") from exc
    commit = result.stdout.strip()
    return {
        "path": str(source.resolve()),
        "commit": commit,
        "dirty": bool(status.stdout.strip()),
        "pinned": commit == SOURCE_COMMIT and not status.stdout.strip(),
    }


def _copy_source_to_private(source: Path, output: Path) -> Path:
    """Copy a pinned source tree under the private receipt directory.

    Gradle writes build/cache state beside a project.  Running from this copy
    keeps the caller's checkout read-only and makes any experiment output
    auditable under one private root.  Symlinks are rejected instead of copied
    through an unexpected host path.
    """

    source = _regular_directory(source, "aglose source")
    for directory, dirs, names in os.walk(source, followlinks=False):
        if any((Path(directory) / name).is_symlink() for name in (*dirs, *names)):
            raise AgloseExperimentError("aglose source contains a symlink")
    private = output / "source"
    if private.exists():
        raise AgloseExperimentError("private experiment source already exists")
    try:
        shutil.copytree(
            source,
            private,
            symlinks=False,
            ignore=shutil.ignore_patterns(".git", ".gradle", "build", "target"),
        )
    except OSError as exc:
        raise AgloseExperimentError("cannot copy aglose source into private experiment root") from exc
    return private


def build_command(
    source: Path,
    fixture: Path,
    *,
    package: str | None = None,
    gradle_task: str = "run",
) -> list[str]:
    """Build the explicit, offline Gradle/JVM entry point.

    The task is configurable because aglose has changed its Gradle project
    layout over time.  The command remains app-scoped: one APK and one package
    are passed as arguments, and no guest agent or ADB install command appears.
    """

    source = _regular_directory(source, "aglose source")
    fixture = _regular_file(fixture, "fixture APK")
    wrapper = source / "gradlew"
    if wrapper.is_symlink() or not wrapper.is_file():
        raise AgloseExperimentError("aglose Gradle wrapper is missing")
    if not gradle_task or gradle_task.startswith("-") or any(ch in gradle_task for ch in "\n\r"):
        raise AgloseExperimentError("invalid Gradle task")
    args = {"apk": str(fixture.resolve())}
    if package:
        args["package"] = package
    encoded = json.dumps(args, sort_keys=True, separators=(",", ":"))
    return [str(wrapper), "--no-daemon", "--offline", gradle_task, "--args", encoded]


def _normalize_runner_result(result: Any) -> tuple[int, str, str]:
    if isinstance(result, tuple) and len(result) == 2:
        return int(result[0]), _bounded_text(result[1]), ""
    if hasattr(result, "returncode"):
        return int(result.returncode), _bounded_text(getattr(result, "stdout", "")), _bounded_text(
            getattr(result, "stderr", "")
        )
    raise AgloseExperimentError("runner must return (exit_code, stdout) or CompletedProcess")


def extract_view_tree(output: str) -> object | None:
    """Extract a bounded view-tree object from JSONL or one JSON response."""

    candidates = [output.strip(), *output.splitlines()]
    for line in reversed(candidates):
        try:
            value = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict):
            for key in ("view_tree", "viewTree", "views", "nodes"):
                if key in value:
                    return value[key]
            if "package" in value and ("children" in value or "root" in value):
                return value
    return None


def _write_receipt(output: Path, receipt: dict[str, object]) -> None:
    if output.is_symlink():
        raise AgloseExperimentError("experiment output must not be a symlink")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = output / "experiment.json"
    temporary = output / ".experiment.json.tmp"
    temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(target)
    os.chmod(target, 0o600)


def run_experiment(
    output_dir: Path,
    *,
    runner: Runner | None = None,
    source: Path | None = None,
    source_dir: Path | None = None,
    fixture: Path | None = None,
    fixture_apk: Path | None = None,
    expected_package: str | None = None,
    host: dict[str, Any] | None = None,
    command: Sequence[str] | None = None,
    gradle_task: str = "run",
    allow_execution: bool = False,
    workload_id: str = "native-fixture-counter",
    timeout: float = 120.0,
) -> dict[str, object]:
    """Run or record the isolated experiment.

    ``runner`` is intentionally an injection point for offline tests and
    review tooling.  Without it, no process is started unless the caller
    explicitly opts into host execution.  A blocked or failed run is retained
    as evidence and never converted into a successful capability.
    """

    if source is not None and source_dir is not None and Path(source) != Path(source_dir):
        raise AgloseExperimentError("source and source_dir disagree")
    if fixture is not None and fixture_apk is not None and Path(fixture) != Path(fixture_apk):
        raise AgloseExperimentError("fixture and fixture_apk disagree")
    source = (
        Path(source if source is not None else source_dir)
        if source is not None or source_dir is not None
        else None
    )
    fixture = (
        Path(fixture if fixture is not None else fixture_apk)
        if fixture is not None or fixture_apk is not None
        else None
    )

    descriptor = experiment_descriptor()
    started = time.monotonic_ns()
    receipt: dict[str, object] = {
        "schema_version": 1,
        **descriptor,
        "status": "blocked",
        "execution": "synthetic" if runner is not None else "host",
        "workload_id": workload_id,
        "host": host_identity(host),
        "source": None,
        "fixture": None,
        "command": list(command) if command is not None else None,
        "command_exit": None,
        "elapsed_ms": None,
        "version_output": "",
        "stderr": "",
        "returned_view_tree": None,
        "production_route": False,
        "eligibility": "research_only",
        "errors": [],
    }
    try:
        if source is not None:
            receipt["source"] = source_identity(source)
            if receipt["source"]["commit"] != SOURCE_COMMIT:  # type: ignore[index]
                raise AgloseExperimentError("aglose source is not pinned to the required commit")
        if fixture is not None:
            receipt["fixture"] = fixture_identity(fixture, expected_package)
        elif expected_package:
            raise AgloseExperimentError("expected package requires a fixture APK")
        if runner is None and (source is None or fixture is None):
            raise AgloseExperimentError("source and fixture are required for a real experiment")
        if command is None:
            if runner is not None and source is None:
                # The injected probe is the offline contract test.  It may
                # inspect a real fixture, but without the pinned source it
                # cannot establish engine parity or production support.
                command = [BACKEND, "--version"]
                if fixture:
                    command.extend(("--apk", str(fixture.resolve())))
            elif source is None or fixture is None:
                raise AgloseExperimentError("source and fixture are required for a real experiment")
            else:
                command = build_command(source, fixture, package=expected_package, gradle_task=gradle_task)
        receipt["command"] = list(command)
        if runner is None:
            if not allow_execution:
                raise AgloseExperimentError("host execution is not explicitly authorized")
            output = Path(output_dir)
            if output.is_symlink():
                raise AgloseExperimentError("experiment output must not be a symlink")
            output.mkdir(mode=0o700, parents=True, exist_ok=True)
            private_source = _copy_source_to_private(source, output)  # type: ignore[arg-type]
            private_command = build_command(
                private_source, fixture, package=expected_package, gradle_task=gradle_task  # type: ignore[arg-type]
            )
            receipt["private_source"] = str(private_source)
            receipt["command"] = list(private_command)
            try:
                private_env = os.environ.copy()
                private_env["GRADLE_USER_HOME"] = str(output / "gradle-home")
                completed = subprocess.run(
                    private_command,
                    cwd=str(private_source),
                    env=private_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise AgloseExperimentError(f"aglose command failed to start: {type(exc).__name__}") from exc
            exit_code, stdout, stderr = _normalize_runner_result(completed)
        else:
            exit_code, stdout, stderr = _normalize_runner_result(runner(list(command)))
        receipt["command_exit"] = exit_code
        receipt["version_output"] = stdout
        receipt["stderr"] = stderr
        receipt["returned_view_tree"] = extract_view_tree(stdout)
        receipt["status"] = "passed" if exit_code == 0 else "failed"
    except (AgloseExperimentError, OSError, subprocess.SubprocessError, TypeError, ValueError, RuntimeError) as exc:
        receipt["errors"] = [str(exc)[:500] or type(exc).__name__]
    finally:
        receipt["elapsed_ms"] = round((time.monotonic_ns() - started) / 1_000_000, 3)
        _write_receipt(Path(output_dir), receipt)
    return receipt


def _receipt_value(receipt: dict[str, object], *keys: str) -> object:
    value: object = receipt
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def pair_receipts(
    reference: dict[str, object],
    experiment: dict[str, object],
    *,
    workload_id: str | None = None,
) -> dict[str, object]:
    """Bridge two independent arms only when their inputs are truly matched.

    This bridge is deliberately stricter than comparing a version string.  It
    requires the same APK digest, package, host identity and workload.  The
    aglose source commit is retained as an arm-specific fact, not mistaken for
    parity with the reference engine.
    """

    checks = {
        "workload_id": workload_id or reference.get("workload_id"),
        "fixture_sha256": _receipt_value(reference, "fixture", "sha256"),
        "experiment_fixture_sha256": _receipt_value(experiment, "fixture", "sha256"),
        "package": _receipt_value(reference, "fixture", "package"),
        "experiment_package": _receipt_value(experiment, "fixture", "package"),
        "host_id": _receipt_value(reference, "host", "host_id"),
        "experiment_host_id": _receipt_value(experiment, "host", "host_id"),
    }
    reasons: list[str] = []
    if not checks["workload_id"] or checks["workload_id"] != experiment.get("workload_id"):
        reasons.append("workload identity differs")
    if not checks["fixture_sha256"] or checks["fixture_sha256"] != checks["experiment_fixture_sha256"]:
        reasons.append("fixture digest differs or is missing")
    if not checks["package"] or checks["package"] != checks["experiment_package"]:
        reasons.append("fixture package differs or is missing")
    if not checks["host_id"] or checks["host_id"] != checks["experiment_host_id"]:
        reasons.append("host identity differs or is missing")
    eligible = not reasons and reference.get("status") == "passed" and experiment.get("status") == "passed"
    return {
        "schema_version": 1,
        "status": "paired" if eligible else "blocked",
        "eligible": eligible,
        "comparison": "matched independent arms" if eligible else "not comparable",
        "reasons": reasons,
        "workload_id": checks["workload_id"],
        "fixture_sha256": checks["fixture_sha256"],
        "package": checks["package"],
        "reference": {
            "backend": reference.get("backend"),
            "status": reference.get("status"),
            "source_commit": reference.get("source_commit"),
        },
        "experiment": {
            "backend": experiment.get("backend"),
            "status": experiment.get("status"),
            "source_commit": experiment.get("source_commit"),
        },
    }


# Names used by report consumers; keeping aliases avoids each runner inventing
# a slightly different meaning for the paired-evidence handoff.
bridge_paired_evidence = pair_receipts
paired_evidence = pair_receipts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--package", dest="expected_package")
    parser.add_argument("--gradle-task", default="run")
    parser.add_argument("--workload-id", default="native-fixture-counter")
    parser.add_argument("--allow-execution", action="store_true")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    receipt = run_experiment(
        args.output,
        source=args.source,
        fixture=args.fixture,
        expected_package=args.expected_package,
        gradle_task=args.gradle_task,
        allow_execution=args.allow_execution,
        workload_id=args.workload_id,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
