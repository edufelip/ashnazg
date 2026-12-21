"""Verify two locally built Android artifacts without installing or launching them."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from .android_abi_estimate import (
    AbiEstimateError, estimate, group_by_abi, read_native_entries, verify_single_abi_output,
)


def _output(command: list[str]) -> str:
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=90)
        if not 0 < len(result.stdout) <= 2 << 20:
            raise AbiEstimateError("missing or oversized verifier output")
        return result.stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        raise AbiEstimateError("APK inspection or signature verification failed") from error


def _signers(tool: Path, artifact: Path) -> list[str]:
    raw = _output([str(tool), "verify", "--print-certs", str(artifact.absolute())])
    matches = re.findall(r"^Signer #([1-9]\d*) certificate SHA-256 digest: ([0-9a-fA-F]{64})\r?$", raw, re.M)
    if not matches or [int(n) for n, _ in matches] != list(range(1, len(matches) + 1)):
        raise AbiEstimateError("cannot establish the APK signer set")
    return sorted(value.lower() for _, value in matches)


def _identity(tool: Path, artifact: Path, digest: str) -> dict:
    try:
        raw = json.loads(_output([str(tool), "apk-doctor", "--json", str(artifact.absolute())]))
    except ValueError as error:
        raise AbiEstimateError("invalid APK doctor result") from error
    if (not isinstance(raw, dict) or raw.get("execution") != "offline"
            or raw.get("sha256") != digest or not isinstance(raw.get("package"), str)
            or not raw["package"] or not isinstance(raw.get("version_name"), str)
            or not raw["version_name"] or type(raw.get("version_code")) is not int):
        raise AbiEstimateError("missing or inconsistent APK identity")
    return {field: raw[field] for field in ("package", "version_name", "version_code")}


def compare(original: Path, candidate: Path, *, original_sha256: str, abi: str,
            ashnazg: Path, apksigner: Path) -> dict:
    """Check file identity again after external tools to reject stale or replaced inputs."""
    base = estimate(original)
    if not re.fullmatch("[0-9a-f]{64}", original_sha256) or original_sha256 != base["apk_sha256"]:
        raise AbiEstimateError("the universal APK does not match the supplied digest")
    if base["abi_count"] < 2:
        raise AbiEstimateError("expected a multi-ABI reference")
    measured = verify_single_abi_output(candidate, abi, base)
    identities, signers, libraries = [], [], []
    for artifact, digest in ((original, original_sha256), (candidate, measured["apk_sha256"])):
        identities.append(_identity(ashnazg, artifact, digest))
        signers.append(_signers(apksigner, artifact))
        entries = group_by_abi(read_native_entries(artifact)).get(abi, [])
        libraries.append(sorted(item.filename for item in entries))
    if identities[0] != identities[1]:
        raise AbiEstimateError("package or version mismatch")
    if signers[0] != signers[1]:
        raise AbiEstimateError("the two APKs were signed by different certificates")
    if not libraries[0] or libraries[0] != libraries[1]:
        raise AbiEstimateError("native library inventory changed")
    for artifact, digest in ((original, original_sha256), (candidate, measured["apk_sha256"])):
        if estimate(artifact)["apk_sha256"] != digest:
            raise AbiEstimateError("APK changed during verification")
    return {"schema": 1, "status": "signed_output_verified", "scope": "offline_artifact",
            "identity": identities[0], "abi": abi, "reference_sha256": original_sha256,
            "reference_bytes": base["universal_bytes"], "estimate_bytes": base["estimated_bytes_by_abi"][abi],
            "signed_bytes": measured["bytes"], "signed_sha256": measured["apk_sha256"],
            "difference_bytes": measured["difference_bytes"], "within_native_limit": measured["within_native_limit"],
            "native_cap_bytes": base["native_cap_bytes"], "library_count": len(libraries[0]),
            "inventory_sha256": hashlib.sha256("\n".join(libraries[0]).encode()).hexdigest(),
            "signer_count": len(signers[0]), "matching_signers": True, "runtime_qualified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--original-sha256", required=True)
    parser.add_argument("--abi", required=True)
    parser.add_argument("--ashnazg", type=Path, required=True)
    parser.add_argument("--apksigner", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(compare(**vars(args)), indent=2, sort_keys=True))
    except (OSError, AbiEstimateError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
