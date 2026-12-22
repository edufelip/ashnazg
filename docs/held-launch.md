# Hold a verified Android fixture launch

Use a prebooted, disposable test emulator. The runner installs both APKs, clears
the fixture, starts instrumentation and owns the session until cleanup. This
protocol accepts only an explicit `adb` request for `dev.ashnazg.fixture`.
It provides a short pause for a supervising process to inspect readiness
and decide whether to run the planned actions. The original process keeps
the lease and the only control channel.

Android can keep changing its configuration after `sys.boot_completed`. Applying
wallpaper colors, for example, destroys and recreates a running app and resets
its in-memory state. If the guest has been up for less than two minutes, startup
waits for 20 seconds without a configuration change before it installs anything.
An unreadable configuration or one that never settles ends startup with an error.

## Run one pinned flow

Follow [Pin both APKs](parallel-testing.md#pin-both-apks-before-execution)
to define `bin` and create `request` from the repository root. The example
below uses that request's absolute APK paths. It copies the increment case
into a new, private directory, plans it in held mode and pins that plan's
workload digest. A plan with different APK bytes, flow contents or launch
mode cannot authorize this execution.

~~~sh
umask 077
python3 - "$bin" "$request" "$FIRST_TEST_EMULATOR" <<'PY'
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

binary, original, serial = sys.argv[1:]
root = Path(tempfile.mkdtemp(prefix="ashnazg-held-")).resolve()
suite = root / "flows"
suite.mkdir()
shutil.copy("examples/suites/eight/increment.json", suite)
payload = dict(json.loads(Path(original).read_text()), suite=str(suite))
payload.pop("workload_sha256", None)
request = root / "request.json"
request.write_text(json.dumps(payload))
plan = json.loads(subprocess.check_output(
    [binary, "run", "--plan", request, "--hold-ready"]))
payload["workload_sha256"] = plan["workload_sha256"]
request.write_text(json.dumps(payload))
out = root / "result"
with subprocess.Popen(
    [binary, "run", "--execute", request, "--hold-ready",
     "--serial", serial, "--output", out],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
) as child:
    try:
        for expected, command in [("ready", "observe"), ("observed", "continue")]:
            message = json.loads(child.stdout.readline())
            if message.get("status") != expected:
                raise RuntimeError("launch did not reach the expected state")
            reply = {k: message[k] for k in ("session_id", "generation", "sequence")}
            print(json.dumps(dict(reply, op=command)), file=child.stdin, flush=True)
        summary = json.loads(child.stdout.readline())
    finally:
        child.stdin.close()
    code = child.wait()
print(out, summary["status"], summary["run_id"], summary["manifest_sha256"])
verified = subprocess.run([binary, "verify", out, "--run-id", summary["run_id"],
                           "--manifest-sha256", summary["manifest_sha256"]])
if verified.returncode != code:
    raise RuntimeError("stored evidence disagrees with launch")
sys.exit(code)
PY
~~~

## Control and cleanup

The first step must target one visible, enabled fixture `testId`. Startup checks
the installed package bytes, boot, lease, manifest, assignment, focused app,
counter pixels and semantic snapshot. A ready message is an observation.
It does not count as a passed test. Keep the output directory and messages
private. Preserve the final run ID and manifest digest independently.

Send one UTF-8 JSON line per observation and flush it. Echo the current
`session_id`, integer `generation` and integer `sequence` and set `op` to
one of the following values.

| Operation | Effect |
| --- | --- |
| `observe` | Recheck the live guest and emit a newer snapshot with the next sequence. |
| `continue` | Repeat the readiness checks and run the frozen flow once in the same session. |
| `release` | Cancel the flow without dispatching input, then clean up and exit 2. |

The process allows up to 16 replies in a 60-second window with at most
1,024 bytes per reply including the newline. An expired or closed stream,
invalid reply or stale identity ends the hold without starting the flow.
Read the terminal verdict and check cleanup before reusing a guest. Abrupt
loss of the supervising worker may require independent disposal evidence
under the [admission policy](scheduler-acceptance.md).

Ordinary `run --execute` checks fixture startup without pausing. It accepts
an optional `workload_sha256` from its corresponding ordinary plan.
The offline verifier for a passing held run checks both `0.ready.json` and
`0.continued.json` against the assignment, installed app identity, boot,
selector, recorded digests and released lease. It never replays input.
