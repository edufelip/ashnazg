"""Advisory test selection. Always run the full manifest in the shadow lane."""
from pathlib import PurePosixPath

ALWAYS_FULL = ("src/", "runtime/", "platform/", "scripts/", ".github/", "agent-android/agent/",
               "schema/", "schemas/", "ci/", "drivers/", "research/x86sim/")
DEPENDENCIES = {"Cargo.toml", "Cargo.lock", "package.json", "package-lock.json", "build.gradle",
                "settings.gradle", "build.rs", "Makefile", "gradle.properties", "yarn.lock",
                "pnpm-lock.yaml", "build.gradle.kts", "settings.gradle.kts", "Podfile.lock",
                "gradle-wrapper.properties", "libs.versions.toml", "pyproject.toml", "requirements.txt"}


def select(changed, coverage, all_cases, *, needs=None, smoke=(), audit_index=None):
    universe = set(all_cases)
    if not changed or (audit_index is not None and audit_index % 10 == 0):
        return universe
    needed = set(smoke)
    for path in changed:
        if not isinstance(path, str) or not path or "\\" in path or any(ord(c) < 32 for c in path):
            return universe
        item = PurePosixPath(path)
        if (path.startswith(ALWAYS_FULL) or item.name in DEPENDENCIES
                or str(item) != path or item.name.endswith(".schema.json")
                or item.is_absolute() or ".." in item.parts or not coverage.get(path)):
            return universe
        needed.update(coverage[path])
    todo = list(needed)
    while todo:
        for dependency in (needs or {}).get(todo.pop(), ()):
            if dependency not in needed:
                needed.add(dependency)
                todo.append(dependency)
    return needed if needed and needed <= universe else universe


def audit(selection, full_results):
    missed = sorted(k for k, v in full_results.items() if k not in selection and v != "passed")
    return {"missed": missed, "require_full": bool(missed) or not full_results}


def shadow(root, run_id, digest, mapping, changed, index):
    """Audit a proposed selection against an already complete first-attempt run."""
    from pathlib import Path
    from .suite_evidence import check_manifest, verify
    from .suite_io import encode, read, sha
    from .suite_plan import MAX_MANIFEST, names
    root = Path(root)
    result = verify(root, run_id, digest)
    if (result["status"] not in {"passed", "failed"} or
            any(s not in {"passed", "failed"} for s in result["cases"].values())):
        raise ValueError("a complete, independently verified run is required")
    manifest = check_manifest(read(root / "manifest.json", MAX_MANIFEST), digest)
    cases = manifest["cases"]
    if (not isinstance(changed, list) or any(not isinstance(p, str) or not p for p in changed)
            or type(index) is not int or index <= 0):
        raise ValueError("invalid changes or audit index")
    valid = False
    selected = set(cases)
    try:
        if (type(mapping["schema"]) is int and mapping["schema"] == 1
                and mapping["workload_sha256"] == manifest["workload_sha256"]
                and isinstance(mapping["coverage"], dict)):
            coverage = {key: names(values) for key, values in mapping["coverage"].items()}
            smoke = names(mapping.get("smoke", []))
            if (not set(smoke) <= set(cases)
                    or any(not set(ids) <= set(cases) for ids in coverage.values())):
                raise ValueError("unknown case in coverage")
            selected = select(changed, coverage, cases, smoke=smoke,
                              needs={k: case["needs"] for k, case in cases.items()}, audit_index=index)
            valid = True
    except (KeyError, TypeError, ValueError):
        pass
    expanded = {f"{name}#{r}" for name, r in manifest["entries"] if name in selected}
    report = audit(expanded, result["cases"])
    # Report input indexes, not arbitrary private filenames from a branch diff.
    report.update(schema=1, mode="shadow", full_suite_ran=True, mapping_valid=valid,
                  run_id=run_id, manifest_sha256=digest, selected=sorted(expanded),
                  change_indexes=list(range(len(changed))) if report["missed"] else [],
                  add_to_coverage=sorted({item.split("#")[0] for item in report["missed"]}))
    report["require_full"] |= selected == set(cases)
    report["selection_sha256"] = sha(encode({"manifest_sha256": digest, "selected": report["selected"]}))
    report["workload_sha256"] = manifest["workload_sha256"]
    return report


def next_coverage(mapping, changed, report):
    """Fail closed on a miss, and keep the regression in the mandatory smoke set."""
    if not report["mapping_valid"] or mapping["workload_sha256"] != report["workload_sha256"]:
        raise ValueError("a current, validated map is required")
    coverage = {path: list(cases) for path, cases in mapping["coverage"].items()}
    added = set(report["add_to_coverage"])
    for index in report["change_indexes"]:
        path = changed[index]
        coverage[path] = sorted(set(coverage[path]) | added)
    return dict(schema=1, workload_sha256=report["workload_sha256"], coverage=coverage,
                smoke=sorted(set(mapping.get("smoke", [])) | added))


def main():
    import argparse
    import json
    from .suite_io import read, decode, persist, encode, sha
    parser = argparse.ArgumentParser(description="Audit proposed selection after a complete suite")
    parser.add_argument("--run", nargs=3, metavar=("DIR", "ID", "SHA256"), required=True)
    parser.add_argument("--coverage", required=True)
    parser.add_argument("--changed", required=True, help="JSON list of repository-relative paths")
    parser.add_argument("--index", required=True, type=int)
    parser.add_argument("--next-coverage", help="Write a new private coverage map with missed cases included")
    args = parser.parse_args()
    try:
        mapping = decode(read(args.coverage))
        changed = decode(read(args.changed))
        report = shadow(*args.run, mapping, changed, args.index)
        if args.next_coverage:
            content = encode(next_coverage(mapping, changed, report))
            persist(args.next_coverage, content)
            report["next_coverage_sha256"] = sha(content)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        print(json.dumps({"mode": "shadow", "require_full": True, "error": "unverified_input"}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 1 if report["missed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
