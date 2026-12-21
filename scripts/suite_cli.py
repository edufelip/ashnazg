"""Entrypoint loaded by the Rust CLI with a private copy of the bundled scripts."""
import json
import re
import signal
import tempfile
import threading
import time
from pathlib import Path

from .suite_evidence import verify
from .suite_io import MIB, persist, read, sha
from .suite_plan import freeze
from .suite_runner import run_suite


class PillowRequired(ImportError):
    """The fixture's pixel checks need Pillow; found before any guest is touched."""


def prepare(options):
    # Planning a second mode with the same input pins must leave the first
    # manifest's identity intact, even with a shallow copy of the request.
    options["inputs"] = dict(options["inputs"])
    if options["platform"] == "android":
        options["inputs"]["cleanup_protocol"] = "adb-v1"
    if "inspection" in options:
        options["inputs"]["launch_protocol"] = "adb-hold-v1" if options.get("hold_ready") else "adb-ready-v1"
    manifest = freeze(options["suite"], options["workers"], options["strategy"],
                      platform=options["platform"], inputs=options["inputs"],
                      capabilities=options.get("capabilities"))
    if options.get("workload_sha256") not in (None, manifest["workload_sha256"]):
        raise ValueError("workload changed")
    if options.get("hold_ready"):
        from .suite_launch import ready_step
        if ("inspection" not in options or len(manifest["entries"]) != 1
                or (options["execute"] and not options.get("workload_sha256"))):
            raise ValueError("hold requires one digest-pinned launch")
        ready_step(next(iter(manifest["cases"].values())))
    if options["execute"] or "inspection" in options:
        from .suite_android import check_steps
        for case in manifest["cases"].values():
            check_steps(case)
    if not options["execute"]:
        return manifest
    serials = options["serials"]
    if (not serials or any(not re.fullmatch(r"emulator-[1-9][0-9]{3,4}", s) for s in serials)
            or len(set(serials)) != len(serials) or options["platform"] != "android"):
        raise ValueError("explicit, unique emulator serials required")
    return manifest


def execute(binary, options, manifest, epoch):
    from .suite_android import AndroidWorker
    try:
        from PIL import Image
        del Image
    except ImportError as exc:
        raise PillowRequired("install Pillow for the Python that runs the suite") from exc
    cancel = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: cancel.set())
    with tempfile.TemporaryDirectory(prefix="ashnazg-apks-") as staging:
        paths = []
        for key in ("agent", "fixture"):
            path = Path(staging) / f"{key}.apk"
            content = read(options[key], 128 * MIB)
            if sha(content) != options["inputs"][key]:
                raise ValueError("APK identity changed")
            persist(path, content)
            paths.append(path)
        if "inspection" in options:
            from .suite_launch import LaunchWorker
            serial, = options["serials"]
            workers = [LaunchWorker(binary, serial, paths, options["inputs"], hold=options["hold_ready"])]
        else:
            workers = [AndroidWorker(binary, serial, paths, options["inputs"]) for serial in options["serials"]]
        return run_suite(manifest, options["output"], workers, cancel,
                         previous=options.get("history"), epoch=epoch)


def main(binary, options):
    epoch = time.monotonic_ns()
    try:
        if "verify" in options:
            result = verify(options["verify"], options["run_id"], options["manifest_sha256"])
        else:
            try:
                manifest = prepare(options)
            except (OSError, TypeError, KeyError, ValueError, RecursionError):
                if "inspection" not in options:
                    raise
                print(json.dumps(dict(options["inspection"], reasons=["invalid_or_unsupported_suite"])))
                return 2
            if not options["execute"]:
                if "inspection" in options:
                    print(json.dumps(dict(options["inspection"], eligible_for_launch=True,
                                          backend="adb", workload_sha256=manifest["workload_sha256"],
                                          cases=len(manifest["entries"]))))
                    return 0
                # Flow values and assertion text belong only in the private manifest.
                print(json.dumps({k: v for k, v in manifest.items() if k != "cases"}, sort_keys=True))
                return 0
            result = execute(binary, options, manifest, epoch)
        print(json.dumps(result, sort_keys=True))
        return result["exit_code"]
    except (KeyError, OSError, ValueError, TypeError, ImportError, RuntimeError, RecursionError) as exc:
        # Avoid printing exceptions containing raw test input, paths or child stderr.
        print(json.dumps({"status": "blocked", "reason": type(exc).__name__}))
        return 2
