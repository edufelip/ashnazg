"""Extract matching simulator binaries from a single universal Meer build, without retagging."""
import argparse
import json
from pathlib import Path
import shutil

from verify_app import verify_app


def split(source, output):
    report = verify_app(source)
    if not report["valid"] or report["bundle_id"] != "com.edufelip.meer.dev":
        raise ValueError(f"expected the Meer DEV simulator build: {report['errors']}")
    entries = [report["executable"], *report["embedded"]]
    archs = ("arm64", "x86_64")
    for item in entries:
        if sorted(s["architecture"] for s in item["slices"] if s["platform"] == 7) != list(archs):
            raise ValueError(f"{item['path']} requires both iOS simulator architectures")
    if not (source / "main.jsbundle").is_file():
        raise ValueError("embedded Hermes bundle required")
    if any(path.is_symlink() for path in source.rglob("*")):
        raise ValueError("expected a standalone app without symlinks")
    output.mkdir(mode=0o700, parents=True)
    for arch in archs:
        dest = output / arch / source.name
        shutil.copytree(source, dest)
        for item in entries:
            sl = next(s for s in item["slices"] if s["architecture"] == arch and s["platform"] == 7)
            with (source / item["path"]).open("rb") as stream:
                stream.seek(sl["file_offset"])
                data = stream.read(sl["size"])
            if len(data) != sl["size"]:
                raise ValueError("truncated slice")
            (dest / item["path"]).write_bytes(data)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(split(args.app, args.output), indent=2))
