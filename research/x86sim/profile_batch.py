"""Stage an exported DEV bundle once and verify a strict fresh-device batch."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from app_profiles import get_profile, check_fixture
from trial import digest, write
from verify_app import verify_app


def stage(base, export, dest, profile, signer):
    if base.is_symlink() or export.is_symlink() or dest.exists():
        raise ValueError("expected a private base, export and fresh output")
    info = verify_app(base)
    check_fixture(base, info, profile)
    for root in (base, export):
        if any(p.is_symlink() or not (p.is_dir() or p.is_file()) for p in root.rglob("*")):
            raise ValueError("unexpected link or special file in inputs")
    bundle = export / "main.jsbundle"
    with bundle.open("rb") as new, (base / bundle.name).open("rb") as old:
        header = new.read(12)
        if len(header) != 12 or header != old.read(12):
            raise ValueError("different Hermes version")
    assets = export / "assets" / "assets"
    if not assets.is_dir() or not any(p.is_file() for p in assets.rglob("*")):
        raise ValueError("missing exported assets")
    shutil.copytree(base, dest)
    if (dest / "assets").exists():
        shutil.rmtree(dest / "assets")
    shutil.copytree(assets, dest / "assets")
    shutil.copyfile(bundle, dest / bundle.name)
    subprocess.run([signer, "sign", dest], check=True, stdout=subprocess.DEVNULL)
    check_fixture(dest, verify_app(dest), profile)
    if digest(dest / bundle.name) != digest(bundle):
        raise ValueError("signed app does not contain exported bytecode")


def batch(cli, profile, app, out, count, wait, priority=None):
    info = verify_app(app)
    check_fixture(app, info, get_profile(profile))
    out.mkdir(mode=0o700)
    cli = str(cli)
    hashes = [digest(app / k) for k in (info["executable"]["path"], "main.jsbundle")]
    write(out / "inputs.json", {"profile": profile, "count": count, "app": hashes[0], "hermes": hashes[1]})
    log = out / "batch.log"
    with log.open("xb") as stream:
        for i in range(count):
            # Let Actions acquire the device between qualification trials.
            while priority and priority.exists():
                time.sleep(10)
            command = [cli, "x86sim", "trial", "--profile", profile, "--app", app,
                       "--wait-for-host", str(wait), "--quiet-host"]
            trial = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT)
            write(out / "progress.json", {"attempted": i + 1, "exit": trial.returncode})
            if trial.returncode:
                break
    with (out / "verdict.json").open("xb") as verdict:
        checked = subprocess.run([cli, "x86sim", "qualify", log, "--count", str(count),
                                  "--profile", profile, "--expect-app-sha256", hashes[0],
                                  "--expect-hermes-sha256", hashes[1]], stdout=verdict)
    return not trial.returncode and not checked.returncode and json.loads(
        (out / "verdict.json").read_text())["qualified"] is True


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("base", type=Path)
    parser.add_argument("export", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--count", type=int, default=1, choices=range(1, 301), metavar="N")
    parser.add_argument("--wait", type=int, default=900)
    parser.add_argument("--priority", type=Path)
    args = parser.parse_args()
    prefix = Path(os.environ["ASHNAZG_X86SIM_PREFIX"]).resolve(strict=True)
    os.environ["ASHNAZG_X86SIM_HOME"] = str(prefix / "share/ashnazg/x86sim")
    root = Path(os.environ["X86SIM_TRIAL_ROOT"])
    profile = get_profile(args.profile)
    args.out.mkdir(mode=0o700)
    app = args.out / args.base.name
    stage(args.base, args.export, app, profile, root / "state/data/x86sim/app/0.13.1/bin/rcodesign")
    if not batch(prefix / "bin/ashnazg", args.profile, app, args.out / "results",
                 args.count, args.wait, args.priority):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
