# Google Android CLI APKSim adapter

This is an experimental, local-only qualification lane. It is not a default
Android backend: `google-apksim` remains unqualified and the router exposes no
capabilities for it. The independent `aglose/apksim` experiment is not used by
this adapter.

## Pinned surface

The adapter follows the `callstack/agent-device` Android CLI surface at commit
`47229b56a1f1746c5a3a29f462f2d549e6f81fa`. The locally approved executable is
an explicit canonical absolute path, and its executable and fixture SHA-256
digests are checked immediately before use.

The accepted synthetic CLI contract is version `android apksim 0.1.0`. Before
installing or launching anything, the adapter runs these exact argv forms with
`ANDROID_CLI_APKSIM=1`:

```text
<approved-cli> apksim -- --version
<approved-cli> apksim -- --help
```

The probe must report that exact version and advertise the `--instance`,
`dump-views`, and `control.sock` tokens. Version or help drift is a hard
failure; the adapter does not substitute another CLI or the JVM experiment.

## Instance and socket contract

Each lease gets one explicit instance name:

```text
dev.ashnazg.fixture-<32 hexadecimal session id>
```

The CLI receives the fixture package and this instance on every install/run
operation. The private socket is expected at:

```text
<private HOME>/.apksim/run/<instance>/control.sock
```

`HOME`, `.apksim`, `run`, and the instance directory must be owned by the
current local user and mode `0700`. The socket must be an actual Unix socket,
have the same owner, and mode `0600`; symlinks, other owners, or any path
outside that exact instance directory are rejected before a request.

`dump-views` is accepted only when its top-level `package` and `instance`
fields exactly match `dev.ashnazg.fixture` and the selected instance. A
focused window must independently carry those exact `package` and `instance`
fields and an object-valued `root`. Window titles are presentation data and
are never used as foreground identity.

## Bounded lifecycle

Probe commands have a five-second deadline, install has a 120-second deadline,
control reads/writes have five/three-second socket deadlines, and readiness is
bounded to 15 seconds. A failed probe, install, launch, identity check, or
readiness check kills and reaps the owned child and best-effort drains the
lease. `stop` waits for graceful exit, kills a remaining child within a bounded
deadline, and releases the lease only after the instance socket is proven gone.
An unverified socket or cleanup failure leaves the adapter ineligible rather
than claiming a usable session.

No live host action is performed by the offline unit tests. Enabling this lane
still requires a separately approved execution phase and a successful pinned
probe; no qualification or routing claim follows from these tests alone.
