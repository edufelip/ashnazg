# Ashnazg session authority

Ashnazg sessions are local leases for one worktree and one owner. A lease is
identified by an opaque random session_id, a positive generation, an explicit
owner_id, a private proof, and a UTC expiry. A worktree path, process ID,
endpoint, or friendly name is never enough to authorize a backend operation.

## CLI

The state root is selected in this order:

1. ASHNAZG_STATE_ROOT, when explicitly set;
2. XDG_STATE_HOME/ashnazg;
3. HOME/.local/state/ashnazg.

The root and all session directories are private. Start a lease and write its
proof to a new 0600 file:

~~~sh
ashnazg session start \
  --worktree /absolute/worktree \
  --owner-id agent-a \
  --backend redroid \
  --mode fresh \
  --client-kind cli \
  --ttl-seconds 300 \
  --owner-pid SUPERVISOR_PID \
  --proof-out /private/run/agent-a.proof
~~~

The JSON result contains the safe identity, lifecycle fields, published
endpoints and the optional action scope (including package IDs and grants). It never contains the proof. Read-only status does not require a
proof:

~~~sh
ashnazg session status --session-id SESSION_ID
ashnazg session list
~~~

Every mutating or side-effect assertion supplies the proof file explicitly:

~~~sh
ashnazg session assert \
  --session-id SESSION_ID --generation 1 --owner-id agent-a \
  --proof-file /private/run/agent-a.proof --operation input

ashnazg session renew \
  --session-id SESSION_ID --generation 1 --owner-id agent-a \
  --proof-file /private/run/agent-a.proof --ttl-seconds 300

ashnazg session drain \
  --session-id SESSION_ID --generation 1 --owner-id agent-a \
  --proof-file /private/run/agent-a.proof
~~~

cleanup takes only credentials, app-data, or process-group; it never accepts
an arbitrary path or an “all sessions” switch. Recovery is allowed only after
expiry, a dead owner binding whose process start identity matches, and a
verified drained backend. A recovered lease receives a new generation and a
new proof. If the command cannot create the new proof file, the lease keeps
its old generation:

~~~sh
ashnazg session recover \
  --session-id SESSION_ID --owner-id agent-b \
  --proof-out /private/run/agent-b.proof
~~~

The current owner can inspect the private development-root set and pin the app
identity before handing the lease to a backend. `roots` is the only command
that returns those private paths; a normal handle still omits them. Pinning is
write-once for the lease generation, and verification checks both the record
and the private marker:

~~~sh
ashnazg session roots \
  --session-id SESSION_ID --generation 1 --owner-id agent-a \
  --proof-file /private/run/agent-a.proof

ashnazg session pin-bundle \
  --session-id SESSION_ID --generation 1 --owner-id agent-a \
  --proof-file /private/run/agent-a.proof \
  --bundle-id com.example.app.dev \
  --digest 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef

ashnazg session verify-bundle \
  --session-id SESSION_ID --generation 1 --owner-id agent-a \
  --proof-file /private/run/agent-a.proof \
  --bundle-id com.example.app.dev \
  --observed-bundle-id com.example.app.dev
~~~

## Operation contract

Adapters call begin_operation immediately before a side effect and call the
returned guard's check after every awaited or child-process boundary. A
generation change, owner change, expiry, release, or proof mismatch rejects
the operation. Expiry stops new work, not teardown: until the lease is
recovered, its proof holder can still drain, confirm, clean up and release it.
Starting an operation never waits for a conflicting one; it fails with
`operation_in_progress` and can be tried again. drain stops new operations but does not claim that a backend
was disposed; an adapter calls confirm_drained only after joining its owned
process group and checking cleanup. release then requires that verified
drained flag.

Session state is stored as private lease.json, lease.lock, and dedicated root,
credentials, metro, mock, reverse, and evidence directories. Lease records
contain only the SHA-256 digest of the private proof. Records are written
through a temporary 0600 file, fsync, rename, and directory fsync under the
cross-process registry lock.

Released sessions stay on disk until you remove them. So that they do not slow
down every start, endpoint publication and recovery, the state root also holds
a private `released.index`. It lists released records with the inode, size and
timestamps of each lease.json. A start, publication or recovery still checks
the type, owner and permissions of every session directory, but does not read a
record again while its file is exactly as listed. Any write to the record, also
by an older Ashnazg version or by hand, makes it read again. The index is only
a cache: a missing, damaged or untrusted one is ignored and rebuilt, and you can
delete it at any time. `session list` and `session status` do not use it.

## Isolation and delayed work

The authority creates one additional private `app/` directory for staged
bundles. A backend obtains the complete development-root set from the current
fence (`app`, `metro`, `mock`, `reverse`, and `evidence`). Two owners in the
same canonical worktree therefore have different roots even when they select
the same branch label. A backend must not derive a cache, mock, reverse
mapping, or app path from the worktree or PID.

Before install or launch, the supervisor binds a safe bundle identity (bundle
ID plus a 64-character digest) to the session epoch. A later bind with a
different branch/build, or an observed bundle ID that differs from the bound
ID, fails without replacing the original marker. The marker contains no
credential, token, or bearer value.

`reserve_endpoints` binds loopback listeners with port zero and publishes the
kernel-selected addresses while those listener objects are still held. The
authority rejects duplicate names, non-loopback addresses, privileged ports,
and addresses already published by another live lease. Teardown drains the
lease, drops its listeners, confirms disposal, and only then clears the
published endpoints. A replacement lease may reuse the port after that point;
an old fence cannot publish it because its generation is stale.

Every delayed operation has a pre-check and a post-check. The post-check is
required after a child process, socket write, or awaited backend call returns;
success from that child is not evidence that the generation stayed current.
If recovery advances the generation during a delayed operation, the old
operation reports `stale_generation`, emits no late frame, and does not clean
up or publish the replacement lease.

Recovery is compare-and-swap under the registry and per-session locks. It
requires an expired lease, a dead owner whose PID start identity still matches
the recorded binding, and a verified drained backend. A PID that is reused by
another process does not satisfy the binding. Recovery does not kill by name,
scan ports, or reset a broad directory; a foreign process and a sentinel file
outside the owned target remain untouched. Credential reset and targeted
cleanup refuse symlinks, replacement inodes, non-private files, and stale
fences, leaving the observed object in place on mismatch.

## Admission reconciliation

`ashnazg capacity --hold ID` retains its reservation when its supervisor exits
before it has reported verified teardown. A retained reservation is not released
by timeout, PID alone, or a broad cleanup. An independent local verifier may
reconcile exactly one reservation with a private 0600 JSON receipt:

~~~sh
ashnazg capacity --reconcile ID --disposal-proof /private/run/ID.disposal.json
~~~

The receipt is schema version 1 and must match the retained reservation's
`session_id`, `generation`, `owner_id`, PID, PID start identity, and
`reservation_id`. It must set `backend_disposed`, `endpoints_closed`,
`credentials_reset`, and `process_group_empty` to `true`, and its `verified_by`
identity must differ from the dead lease owner. The admission command and the
session authority both independently verify that the recorded owner PID is
dead with the same start identity before clearing the lease.

The disposal fields are trusted local operator assertions. The verifier name
is a label. It does not authenticate a person or prove that a guest was erased.
Only issue the receipt after independently checking the guest, endpoints,
credentials and process group. Reconciliation reads the bounded private file
from a single open descriptor. It performs no backend cleanup itself.

A live owner is refused without changing the ledger. A PID reuse, unknown owner,
malformed or mismatched receipt, or session-authority refusal moves only that
targeted reservation to `quarantined`; quarantined entries continue to consume
capacity and block conflicting resources. They are visible in the capacity JSON
and are never swept by a blanket reconciliation.

## Lease-attached MCP

The legacy `ashnazg mcp` invocation remains unchanged. A generic external MCP
server may opt into the same lease lifecycle with the prefixed attachment
flags, which are intentionally distinct from the Linux iOS provider's existing
flags:

~~~sh
ashnazg mcp \
  --lease-session-id SESSION_ID --lease-generation 1 \
  --lease-owner-id agent-a --lease-proof-file /private/run/agent-a.proof \
  --lease-ttl-seconds 300
~~~

Attachment authenticates the private proof, renews the current generation,
and applies a pre/post `OperationGuard` around every guest snapshot, action,
screenshot, wait, log, and install request. If the generation changes while a
guest call is in flight, the response is rejected as `stale_generation` even
if the guest reported success. The MCP process never releases the lease; its
supervisor remains responsible for drain, backend disposal, and release.

An external Android owner can also [set an action scope at session start](api.md#session-action-scopes).
Scoped leases use record schema 2. The authority checks the policy on load
and preserves it through renewal and recovery. Older hosts reject schema 2.
Use the same host version for all sessions sharing a state root. Ordinary
leases keep schema 1. A generic `session assert` cannot authorize input, tree
reads, screenshots, installation or launch in a scoped lease.

For an install-capable lease without an action scope, pin the identity before serving (or use the
optional startup flags below):

~~~sh
ashnazg mcp \
  --lease-session-id SESSION_ID --lease-generation 1 \
  --lease-owner-id agent-a --lease-proof-file /private/run/agent-a.proof \
  --lease-bundle-id com.example.app.dev \
  --lease-bundle-digest 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
~~~

Lease-attached `app_install` refuses to run without a pinned bundle identity;
launches require an explicit package and verify it against the pinned bundle
ID before and after the awaited install/launch operation. The pinned digest
must be the SHA-256 of the APK file, and the file's own manifest must name the
pinned package; another file is refused before adb runs. The check and the
install use one private copy, so rebuilding the APK meanwhile changes nothing.
Lease-free MCP
clients retain the previous install request shape and behavior.
