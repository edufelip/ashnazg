"""Measure one fresh boot, one warm boot and two launches on a private trial."""
import os

from trial import Trial, defer_stop, wait_for_dev_api, write


def clone_timing(source):
    """Time a disk clone of a stopped empty device, never an authenticated app."""
    clone = Trial(source.out.parent.parent)
    if any(os.path.lexists(p) for p in (clone.device, clone.prefix, clone.state)):
        raise RuntimeError("clone name collision")
    source.report["clone"] = clone.name
    try:
        try:
            clone.stage("clone_requested")
            source.command("clone", source.name, clone.name, timeout=120)
            if not clone.device.is_dir() or clone.device.is_symlink():
                raise RuntimeError("clone missing")
            clone.stage("cloned")
            clone.boot()
        finally:
            with defer_stop():
                clone.cleanup(stopped_template=source.name)
        clone.report["result"] = "pass"
        stages = clone.report["stages"]
        return {
            "copy_s": round(stages["cloned"] - stages["clone_requested"], 3),
            "clone_boot_s": round(stages["services_ready"] - stages["cloned"], 3),
        }
    finally:
        write(clone.out / "result.json", clone.report)


def run(t, app, bundle, *, measure_clone=False):
    """Enter after the first boot. Leave teardown to Trial.run."""
    t.command("stop", t.name, timeout=90)
    t.stage("cold_stop")
    t.cg = None
    clone = clone_timing(t) if measure_clone else {}
    t.stage("warm_start")
    t.boot()
    t.install(app, bundle)

    target = "login-guest-cta"
    t.report["dev_health"] = wait_for_dev_api(t.sample)
    t.launch(bundle, target)
    t.phone("terminate", bundle)
    t.wait(lambda: not any(a["running"] for a in t.query("app-state", bundle)["apps"]),
           20, "process exit")
    t.stage("process_exited")

    def check_registration():
        if bundle not in t.query("listapps")["apps"]:
            raise RuntimeError("lost LaunchServices registration")

    check_registration()
    t.report["repeat_dev_health"] = wait_for_dev_api(t.sample)
    t.launch(bundle, target)
    check_registration()

    stages = t.report["stages"]

    def seconds(start, end):
        return round(stages[end] - stages[start], 3)

    t.report["performance"] = {
        **clone,
        "initial_boot_s": seconds("created", "services_ready"),
        "warm_boot_s": seconds("warm_start", "repeat_services_ready"),
        "install_s": seconds("install_requested", "installed"),
        "first_launch_s": seconds("launch_requested", "test_ready"),
        "relaunch_s": seconds("repeat_launch_requested", "repeat_test_ready"),
    }
