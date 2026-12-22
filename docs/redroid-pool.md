# Lease-authorized ReDroid pool

The pool is an opt-in Linux lane. `src/pool.rs` authenticates the session
proof, checks the active `redroid` lease, and forwards one short-lived grant to
the embedded Python worker. Python owns only the private pool state, stopped
template, slot data, clone policy, quarantine records, cache identity and
pressure decisions. It never adopts a container or data directory without the
recorded slot/run identity.

No Docker, ADB, Binderfs mount, or device is touched during argument
validation. `status` is read-only and fails closed when the private state is
missing or malformed.

## Rust CLI

The Rust command places global options before the subcommand:

```sh
ashnazg pool --state-dir /absolute/private/redroid-pool status

ashnazg pool \
  --state-dir /absolute/private/redroid-pool \
  --binder-bootstrap /absolute/private/bin/ashnazg-binderfs \
  --size 2 --profile android15-64only \
  acquire --session-id 0123456789abcdef0123456789abcdef \
  --owner-id agent-a --generation 1 \
  --proof-file /absolute/private/agent-a.proof --mode clean

ashnazg pool \
  --state-dir /absolute/private/redroid-pool \
  --binder-bootstrap /absolute/private/bin/ashnazg-binderfs \
  release --session-id 0123456789abcdef0123456789abcdef \
  --owner-id agent-a --generation 1 \
  --proof-file /absolute/private/agent-a.proof
```

The supported Rust subcommands are `status`, `acquire`, `release`,
`reconnect`, `replenish`, `recover`, `template`, `repair`, and `shrink`.
Acquire modes are exactly `restart`, `reset`, `clean`, and `fresh`.
`--proof-file` also accepts the `--lease-proof` spelling. Every mutating
subcommand uses the existing active Redroid lease proof; this revision has no
separate admin-proof authority API. Mutating operations require an absolute,
private, executable Binderfs bootstrap and a 0600 proof file. `status` does not
require the bootstrap path or a proof.

The pool CLI is pinned to `android15-64only`, the only profile accepted by the
existing private Binderfs bootstrap validator. The standalone Python manager
may still read legacy `default` state for offline fixtures, but Rust refuses
to launch a mismatched live pool request.

The Rust gateway passes no proof material to Python. Its inherited pipe
contains a worker-bound grant with operation, session, owner, generation,
backend, consent, nonce and expiry. The Python worker redeems the channel once
and checks the same binding before any mutation. Session and owner IDs are
labels, not credentials.

## Slot and data lifecycle

Each private state root contains `pool.lock`, atomically replaced `pool.json`,
slot data, `template/`, and `quarantine/`. A slot records its slot/run and
container identity, isolated loopback ADB port, image/profile, Binder mode,
mode, lease labels, template/cache keys, idle time and failure reason.

The four modes have deliberately different semantics:

| Mode | Behavior |
| --- | --- |
| `restart` | Reuses the exact ready/active slot and owner generation. It does not wipe data or silently boot a replacement. |
| `reset` | Calls the supervisor's explicit package-reset contract. A missing or failed reset quarantines the slot; it never falls back to `clean`. |
| `clean` | Clones the verified stopped-clean template with reflink/snapshot when available, otherwise a bounded, measured full copy. A test-only fake supervisor may create an empty root when no template exists; the live supervisor path refuses a missing template. |
| `fresh` | Allocates a new private data root from the pinned image and does not reuse template or prior user data. |

Release stops and removes only the supervisor whose recorded ownership labels
match. It moves slot data to quarantine before returning a free slot and emits
verified cleanup evidence. A failed cleanup leaves the slot quarantined. When
Docker reports that the container does not exist, there is nothing left to
remove and cleanup succeeds. Any other Docker error stays unverified. So does a
launch Docker never answered, until an operator runs `repair`; if its container
still appears later, the slot's next boot removes it before using the data.
`release`, `repair` and `recover` also work after the lease has expired.

Use one lease with one `--state-dir`. The check that a lease owns no slot reads
only the pool it was given.

One lease can own several slots: when an `acquire` fails and is retried, the
failed slot stays quarantined under the same lease. Freeing a slot always frees
its port, but the lease ends only when it owns no slot. After a `repair` or
`recover` of the last one, `ashnazg session drain` and `session release` can end
it. A `release` that leaves another slot behind exits with an error that names
the slots still held.

## Template and cloning contracts

Template creation is staged in a private directory. The worker starts the
normal supervisor, waits for its ready receipt, stops the owned container,
measures the data tree, and publishes an atomic manifest containing profile and
image digests, source/APK/asset identities, file count, logical byte count and
data SHA-256. A failed replacement retains the prior published template and
keeps the failed stage under quarantine. The source template is never mutated
by a clone.

The typed `template` command requires verified `--source-sha` and `--app-sha`
values and forwards optional `--agent-sha` and `--fixture-sha` metadata after
validating all supplied hexadecimal lengths. `repair --slot-id SLOT` requires
a matching quarantined receipt before cleanup. `shrink --min-ready N` forwards
only a bounded pressure decision and accepts `pressure`, `normal`, or
`pressure_unknown` results; unknown pressure cannot evict a slot.

`CloneEngine` rejects symlinks, paths outside the pool root, non-private source
roots, filesystem crossings, sparse files, and file/byte budgets that are over
limit. It tries per-file `FICLONE` first, then an injected snapshot backend;
unsupported backends use `copy2` with `O_NOFOLLOW` checks, fsyncs, measured
file/byte accounting and a final source/destination digest comparison. Any
partial destination is marked `clone-incomplete` and the pool moves it to
quarantine before the slot can become ready.

## Replenishment, cache identity and pressure

`Replenisher` is a bounded single-process worker. It persists its PID, process
start identity and monotonic heartbeat, refuses a second live owner, and only
reclaims an owner whose process identity is gone or mismatched. A record that
names the current PID with another start identity is refused. Reclaiming an owner
quarantines the unpublished slots that refill had marked, and their data stays
in place until a label-checked `repair`. A user lease is never reclaimed, even if
it shares the refill's session identity. Each refill claims one free slot at a
time, never adopts an existing warm slot and does not disturb active leases. A failed boot remains
visible as a quarantined slot and receipt rather than being retried
indefinitely. Rust still owns the session-authority scheduler and boot-permit
contract. A successfully replenished slot is published `ready` without a
session owner; the next authenticated `clean` acquire adopts its verified
receipt and reconnects the existing guest instead of booting a second one.
Pool preflight validates the private Binder bootstrap before persisting a new
reservation, so an unavailable bootstrap leaves the slot `free`.

The cache key is a versioned SHA-256 over exact APK bytes, package/version,
ordered asset paths and hashes, profile/image digest, source SHA, agent and
fixture APK hashes. A changed key marks a leased slot stale until release and
quarantines old data; an idle ready slot is cleaned and quarantined immediately.
Stale slots cannot be served by `restart` or `clean`, and `fresh` records the
current key.

`PressureMonitor` treats sustained memory PSI (`some avg10 >= 10`, either for
30s of samples or with `avg60 >= 10`, which the kernel has already averaged), an
increased cgroup `oom`/`oom_kill`, or discharging battery at 20% or below as
pressure. For cgroup v2 it resolves the current process's hierarchy from
`/proc/self/cgroup` below `/sys/fs/cgroup`; it does not read a root or sibling
`memory.events` file. If the current cgroup, PSI source or battery source is
absent or malformed, that source is unavailable and the result remains
`pressure_unknown` unless another valid source supplies a decision. This
preflight is read-only. `shrink_idle` evicts oldest unleased ready slots,
retains `min_ready`, and never shrinks active, booting, quarantined or template
data.

Reset is also a persisted transition. The slot becomes `resetting` before the
backend reset call, so another owner cannot release or reconnect it while the
call is in flight. Recovery checks the reset worker PID and start identity and
refuses while that exact worker is still alive. A `booting` slot records its
worker the same way, and a boot can only publish or quarantine the slot while
it still belongs to that run. If the worker is interrupted,
an operator must recover the `resetting` slot through the same label-checked
stale-recovery path used for a boot or drain; the slot is never silently
reused.

Reconnect is explicit and same-owner only. It requires the exact current
generation, an unexpired grant, a matching ready receipt and a supervisor
restore receipt. EOF behavior and terminal guest sessions are unchanged; the
pool does not infer identity from a PID, container name or ADB serial.

Before a slot is published, the worker checks the guest's Binder devices,
input and window services and required tools. A missing one refuses the slot
with `capability_lost`. The stock image does not contain the Ashnazg agent or
fixture; the audit lists them under `not_installed` and accepts the slot.
Derived `lean-` and `display-governor-` profiles must have both.

## Boundary and evidence

The Python pool and private temporary-storage tests are host-only acceptance;
they do not qualify a live ReDroid image, Binderfs isolation, Android reset,
container cleanup, battery savings or display-governor behavior. No private
Binderfs launcher or qualified ReDroid image was available for this checkout's
live run, so those claims remain open.

Template creation, repair and pressure shrink now have typed Rust forwarding
paths, but remain lease-authorized maintenance operations rather than a new
admin-proof system. A separate admin authority can be added later if the
session contract gains one.
