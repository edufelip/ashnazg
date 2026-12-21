from dataclasses import dataclass

@dataclass(frozen=True)
class Job:
    key: str
    estimate_ms: int
    needs: tuple[str, ...] = ()
    locks: tuple[str, ...] = ()

def pick(pending, succeeded, held):
    eligible = (j for j in pending if succeeded.issuperset(j.needs)
                and held.isdisjoint(j.locks))
    return min(eligible, key=lambda j: (-j.estimate_ms, j.key), default=None)


def _history_dimensions(manifest, case_id):
    """Return the stable dimensions used to compare timing history."""

    inputs = manifest.get("inputs", {})
    case = manifest.get("cases", {}).get(case_id, {})
    return {
        "platform": manifest.get("platform"),
        "host_class": inputs.get("host_class"),
        "backend_version": inputs.get("backend_version"),
        "profile": inputs.get("profile"),
        "app_build_family": inputs.get("app_build_family"),
        "case_definition_sha256": case.get("flow_sha256"),
        "seed": inputs.get("seed"),
    }


def _valid_history_row(row, manifest):
    if not isinstance(row, dict) or row.get("attempt") != 1:
        return None
    case_id = row.get("case_id")
    if case_id not in manifest.get("cases", {}):
        return None
    if row.get("dimensions") != _history_dimensions(manifest, case_id):
        return None
    elapsed = row.get("elapsed_ns")
    if type(elapsed) is not int or not 0 < elapsed <= 86_400_000_000_000:
        return None
    return case_id, elapsed


def history(manifest, source):
    """Use first-attempt timings from independently identified clean runs.

    ``source`` remains the original ``(path, run_id, manifest_sha256)`` tuple
    for compatibility.  A sequence of those tuples is also accepted so a
    coordinator can retain a bounded history without teaching the worker
    about an artifact database.  Every source is independently verified and
    malformed or mismatched history is ignored rather than becoming a timing
    or success claim.
    """
    from pathlib import Path
    from statistics import median
    from .suite_evidence import check_manifest, verify
    from .suite_plan import MAX_MANIFEST
    from .suite_io import decode, read

    if not source or not manifest["inputs"].get("profile"):
        return {}
    if (isinstance(source, (list, tuple)) and source and
            isinstance(source[0], (list, tuple))):
        sources = list(source)[-20:]
    else:
        sources = [source]
    samples = {}
    for source_entry in sources:
        try:
            path, run_id, digest = source_entry
            path = Path(path)
            previous = check_manifest(read(path / "manifest.json", MAX_MANIFEST), digest)
            if (previous["inputs"] != manifest["inputs"]
                    or previous["platform"] != manifest["platform"]
                    or verify(path, run_id, digest)["status"] != "passed"):
                continue
            history_path = path / "history.json"
            if history_path.is_file() and not history_path.is_symlink():
                try:
                    indexed = decode(read(history_path, MAX_MANIFEST))
                    if (indexed.get("run_id") == run_id
                            and indexed.get("manifest_sha256") == digest
                            and indexed.get("status") == "passed"):
                        for row in indexed.get("entries", []):
                            valid = _valid_history_row(row, manifest)
                            if valid is not None:
                                key, elapsed = valid
                                samples.setdefault(key, []).append(elapsed)
                        continue
                except (OSError, ValueError, KeyError, TypeError, AttributeError,
                        RecursionError):
                    pass
            for index, (key, _) in enumerate(previous["entries"]):
                if (key not in manifest["cases"] or
                        previous["cases"][key]["flow_sha256"]
                        != manifest["cases"][key]["flow_sha256"]):
                    continue
                assignment = decode(read(path / f"{index}.assigned"))
                row = decode(read(path / f"{index}.cleanup"))
                if assignment.get("attempt") != 1 or row.get("attempt") != 1:
                    continue
                elapsed = row["finished_ns"] - row["started_ns"]
                if type(elapsed) is int and 0 < elapsed <= 86_400_000_000_000:
                    samples.setdefault(key, []).append(elapsed)
        except (OSError, ValueError, KeyError, IndexError, AttributeError, TypeError,
                RecursionError):
            continue
    return {key: max(1, round(median(data[-20:]) / 1_000_000))
            for key, data in samples.items() if data[-20:]}
