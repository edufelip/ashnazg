# Android routing and promotion

Android backend selection has two separate boundaries:

1. A backend descriptor declares a capability schema version, backend version,
   build identity, host identity, execution mode and typed capabilities.
2. A short-lived `ExecutionGate` binds a local session attestation to the
   package, backend and requested action.

The registry requires both boundaries before it returns a backend. A host,
build, backend-version or mode mismatch is a hard refusal. Capability misses
are reported by operation (`install`, `ui_snapshot`, `ui_act`, `screenshot`,
`logs` or `lifecycle`), so an unavailable operation cannot be inferred from a
different successful operation.

`google-apksim` and `aglose-apksim` remain `experimental` descriptors. They
have no promoted capabilities and cannot be selected automatically. A local
experiment may still produce diagnostics, but it does not mutate the registry
or authorize a launch. A legacy `adb` descriptor retains the old
`ui.tree`/`ui.tap`/`ui.text`/`ui.screenshot` list and its 128 MiB limit; it is
versioned as `adb-legacy-v1` but remains unqualified until a host/build probe
and a reference comparison promote it.

`ashnazg run` accepts the original plan fields unchanged. New optional
`host_id`, `build_source_sha`, `backend_version` and `mode` fields are retained
when present for diagnostics. An offline plan never creates trust: `--execute`
is refused with `live_execution_gate_required` until a live session authority
supplies the local attestation. This keeps old plan files readable while
preventing an old or copied plan from launching a process.

Promotion is evidence-driven. The paired journey comparator must match the
workload controls and all required cases. A fast pass paired with a reference
failure returns `suspend`; it is never treated as a candidate. A reference-only
pass remains available for diagnostics, while unmatched, unsupported or
inconclusive pairs cannot promote a backend.
