# Local debugging console

The `console` workflow is a local read model for an already-owned Ashnazg
session. It renders five panels—devices, screenshots, logs, network and
resources—and keeps credential-like fields and URL query material redacted.
The fixture path is deliberately offline:

```sh
python3 -m scripts.workflows console \
  --fixture examples/workflows/console-session.json \
  --html /tmp/ashnazg-console.html
```

The command writes a new mode-0600 file and reports
`live_execution: not_performed`. It does not discover devices, import a
module, execute a command, open a socket or overwrite an existing file.

## Embedding a live local session

Live control is an explicit in-process boundary. A caller must implement
`TrustedSessionAdapter` with the existing authenticated Ashnazg session's
`session_id`, `read_model()` and semantic `dispatch_action()` methods. The
console never loads an adapter from a path or accepts JavaScript/shell code
from the browser.

`examples/workflows/console_server.py` is a runnable loopback-only embedding
sample. It uses the offline fixture adapter so it cannot be mistaken for
device evidence:

```sh
python3 examples/workflows/console_server.py
```

It binds a random port on `127.0.0.1` and prints a short-lived bearer token.
Open the printed address, choose **Connect**, and enter that token. The
unauthenticated page is only a blank shell; it receives no token, session
model or cookie. The entered token stays in page memory and is sent as a
Bearer header. Telemetry is refreshed every two seconds through the trusted
adapter. POST requests additionally require the exact loopback `Origin`.
Stop the sample with `Ctrl-C`; it is not a production service and does not
connect to a device or remote job.

For a real local session, replace only the sample's `FixtureSessionAdapter`
with the session owner's already-authenticated adapter. Keep the server on a
literal loopback address (`127.0.0.1` or `::1`) and keep the token out of URLs,
logs and files.

## Ownership and takeover fence

The controller has one owner and a monotonically increasing input epoch.
Queued agent actions carry `(session_id, owner_id, epoch)` and are discarded
on takeover, expiry, disconnect or return. A human takeover has a bounded
deadline and a visible reason. Expiry leaves the session frozen; it never
silently returns control to the agent. Only the active human owner can return
control, and return creates an `awaiting_snapshot` epoch. The agent remains
fenced until a fresh adapter snapshot is read.

The browser exposes fixed semantic key actions (`Back`, `Home`, `Enter`) while
human-owned. It does not evaluate model text, accept arbitrary URLs, or run
untrusted code. An in-flight action and a takeover are serialized by the
controller lock: whichever transition obtains the lock first is the only one
allowed to dispatch.

Focused offline coverage:

```sh
python3 -B -m unittest -v tests.test_workflow_console
```

The suite covers redaction, untrusted-adapter refusal, stale handoff/ack
rejection, expiry, fresh-snapshot gating, a barrier-controlled race, HTML
escaping, bearer/origin checks and the no-overwrite fixture CLI. It does not
qualify a real device, remote job, browser runtime or production deployment.
