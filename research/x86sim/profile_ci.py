"""Check for trusted Actions requests and publish one advisory status per run attempt."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback

from app_profiles import get_profile

HERE = Path(__file__).resolve().parent
REPOS = {
    "housegains": ("housegains-mono", "main"),
    "mychampions": ("mychampions-mono", "develop"),
    "comradia": ("comradia-mono", "develop"),
    "easypolitics": ("easypolitics", "main"),
}
WORKFLOW = ".github/workflows/ashnazg-ios.yml"


def trusted(run, repo, branch):
    return (run.get("status") == "in_progress" and run.get("event") in ("push", "workflow_dispatch")
            and run.get("head_branch") == branch and run.get("path") == WORKFLOW
            and (run.get("head_repository") or {}).get("full_name") == repo
            and (run.get("repository") or {}).get("full_name") == repo
            and (run.get("actor") or {}).get("login") == "edufelip"
            and (run.get("triggering_actor") or {}).get("login") == "edufelip"
            and bool(re.fullmatch("[0-9a-f]{40}", run.get("head_sha") or ""))
            and all(type(run.get(k)) is int and run[k] > 0 for k in ("id", "run_attempt")))


def github(repo, path, *args):
    res = subprocess.check_output(["gh", "api", f"repos/{repo}/{path}", *args], timeout=30)
    return json.loads(res)


def execute(profile, cfg, run, evidence):
    name, branch = REPOS[profile]
    get_profile(profile)
    repo, sha = Path(cfg["repo"]), run["head_sha"]
    remote = "https://github.com/edufelip/" + name + ".git"
    git = ["git", "-C", repo]
    subprocess.run([*git, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
                    "fetch", "--no-tags", remote, "refs/heads/" + branch], check=True, timeout=120)
    if subprocess.check_output([*git, "rev-parse", "FETCH_HEAD"], text=True).strip() != sha:
        raise ValueError("run is not for the current trusted branch tip")
    subprocess.run([*git, "diff", "--quiet", cfg["base"], "HEAD", "--",
                    "package.json", "bun.lock", ":(glob)**/package.json", ":(glob)**/yarn.lock",
                    ":(glob)**/bun.lock"], check=True)
    with tempfile.TemporaryDirectory(dir=evidence) as folder, (evidence / "ci.log").open("xb") as log:
        temp = Path(folder)
        subprocess.run([HERE / "export-isolated.sh", profile, repo, cfg["base"], sha, temp / "stage"],
                       check=True, stdout=log, stderr=subprocess.STDOUT, timeout=360)
        trial = subprocess.run([sys.executable, HERE / "profile_batch.py", profile, cfg["app"],
                        temp / "stage/build/output", temp / "test", "--wait", "600"],
                       stdout=log, stderr=subprocess.STDOUT)
        if (temp / "test/results").exists():
            (temp / "test/results").rename(evidence / "results")
        trial.check_returncode()


def process(profile, cfg, run, root):
    name, branch = REPOS[profile]
    repo = "edufelip/" + name
    if not trusted(run, repo, branch):
        return
    key = f"{run['id']}-{run['run_attempt']}"
    context = "ashnazg/ios-" + key
    evidence = root / (profile + "-" + key)
    if (evidence / "published").exists():
        return
    if not evidence.exists():
        evidence.mkdir()
        (evidence / "head").write_text(run["head_sha"])
        try:
            execute(profile, cfg, run, evidence)
        except Exception as error:
            with (evidence / "error.log").open("w") as log:
                traceback.print_exc(file=log)
            print(profile, key, type(error).__name__, file=sys.stderr)
        else:
            (evidence / "pass").touch()
    if (evidence / "head").read_text() != run["head_sha"]:
        raise ValueError("run head changed")
    current = github(repo, "actions/runs/" + str(run["id"]))
    if not trusted(current, repo, branch) or any(
            current[k] != run[k] for k in ("id", "run_attempt", "head_sha")):
        return
    ok = (evidence / "pass").exists()
    github(repo, "statuses/" + run["head_sha"], "-X", "POST", "-f", "context=" + context,
           "-f", "state=" + ("success" if ok else "failure"),
           "-f", "description=" + ("Fresh DEV navigation and cleanup verified" if ok else
                                   "DEV canary failed or did not finish. Check private runner evidence."))
    (evidence / "published").touch()


def main():
    os.umask(0o077)
    config = Path(sys.argv[1]).resolve(strict=True)
    cfg = json.loads(config.read_text())
    root = config.parent / "actions"
    root.mkdir(exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (root / "priority").unlink(missing_ok=True)
        for profile, settings in cfg.items():
            name, branch = REPOS[profile]
            try:
                runs = github("edufelip/" + name, "actions/runs?status=in_progress&branch=" + branch)
                for run in runs["workflow_runs"]:
                    if trusted(run, "edufelip/" + name, branch):
                        (root / "priority").touch()
                        try:
                            process(profile, settings, run, root)
                        finally:
                            (root / "priority").unlink(missing_ok=True)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(profile, type(error).__name__, file=sys.stderr)


if __name__ == "__main__":
    main()
