# Linux iOS MCP adapter

The Linux provider is an explicit opt-in bridge for an already-owned x86Sim or
Darling session. Invoke `ashnazg mcp --linux-ios-root DIR` with the matching
`--session-id`, `--generation`, `--owner-id`, and `--proof-file`; the DIR must
be the live lease's `root/` backend directory. The MCP router then constructs a
lease-scoped LinuxIosSession; it never selects this provider from
ASHNAZG_TOKEN, a stale state file, or a discovered simulator.

The adapter invokes the existing Rust ashnazg x86sim wrapper with argv only:

    ashnazg x86sim --root <private-trial-root> session tree
    ashnazg x86sim --root <private-trial-root> session tap-id <resolved-test-id>
    ashnazg x86sim --root <private-trial-root> session type <bounded-value>
    ashnazg x86sim --root <private-trial-root> session screenshot <evidence-path>

No shell string is built, the Darling controller is not called directly, and
the wrapper remains the owner of x86Sim's Python session protocol. tap and
text first request a fresh tree, require exactly one visible and enabled
testId or exact text match, dispatch once, and request another tree. Numeric
IDs, scopes, coordinates, long-press, clear, scroll, back, and deep links are
rejected as unsupported Linux iOS operations.

Every child process is fenced by the authenticated SessionHandle:

- the lease backend must be x86sim or Darling;
- the trial root and evidence directory must be current-user-owned mode 0700
  real directories;
- the proof is authenticated and the lease is renewed before stdio serving;
- ownership and positive generation are checked before spawning and after the
  child returns;
- cancellation and one absolute 60-second request deadline kill the child;
- a cancellation observed before spawn dispatches no command.

Trees are normalized to the shared {snapshotId, nodes, truncated} shape. Nodes
retain testId, role, text, enabled state, bounds, a derived rect, and
visibility. Snapshot IDs are allocated monotonically by the adapter; a
missing or ambiguous selector is an error and never chooses the first match.

Screenshots are written only beneath the lease evidence root. The adapter
rejects existing or symlink destinations, non-PNG data, dimensions above
16,384 pixels, more than 8 MiB, and pixel counts above 64 MiB. The receipt
contains the evidence path, PNG dimensions, byte count, SHA-256, MIME type, and
the snapshot ID observed immediately before capture. Failure evidence is
retained for inspection.

The focused offline checks do not require research/ios-sim-linux, Darling, or
a live device:

    python3 -B -m unittest discover -s tests -p 'test_linux_ios_mcp.py' -v

A live smoke remains separately qualified evidence. It must use a new private
lease, matching proof identity, and preserve that root if the smoke fails.
