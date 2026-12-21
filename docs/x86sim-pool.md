# Private x86Sim pool probe

`scripts/x86sim_pool_probe.py` evaluates the pinned x86Sim pool without
touching the interactive x86Sim root.  The caller must supply a fresh mode
`0700` root.  The probe creates private `HOME`, XDG, and engine data/cache
directories beneath it, records bounded command metadata, and retains the root
on failure.

Before the first stateful command, inspect the pinned checkout's
`docs/USAGE.md` **Device pool** section and pass those exact argv prefixes to
`run_probe`.  The live CLI does this through `documented_commands`; it refuses
to guess a flag from another x86Sim release.

For x86Sim 0.13.1 the checked-in JSON contract is used explicitly: `pool up
N --json`, `pool take --json`, and `pool status --json` return schema-1 JSON;
release is `pool release PHONE --reset erase` and is acknowledged on stderr.
The probe records the binary version, global and pool/subcommand help receipts,
the effective private paths, and the SHA-256 digest of the inspected
`USAGE.md` before allocation. The pinned 0.13.1 executable accepts
`pool --help` for all pool commands. It treats `pool up --help` as an
invalid pool size, so the probe never runs a stateful subcommand to read help.

Before staging any cache or starting a pool, the probe rechecks the
effective data and cache paths in the actual scenario directory. It
requires a schema-1 `check --json` report with a ready runtime, no
failed checks, no phones or active devices, at least 6 GiB of reserve
and a positive device limit covering the requested count. A staged cache
requires a second check. The private process environment requests a 12 GiB
device limit, zero device swap, user namespaces and one device. These
checks complement the host's existing quiet-host and namespace admission.

The one-member scenario uses the following steps.

1. `pool up`, `pool take`, and an opaque lease/build record.
2. `pool release --reset erase` for that lease.
3. Reacquire the member under a new lease and verify the previous marker and
   stale lease identity are absent in a fresh `pool status --json` receipt.
4. Release the new lease, independently verify no active lease and a free,
   ready member with no reset marker, then run
   `pool down --delete`.

An optional second scenario requires a separately qualified engine that
reports capacity for both members. The normal one-device limit blocks
that scenario before allocation. The probe uses another private root, takes two distinct
leases/devices, releases one while the other remains active, releases the
second, and deletes only an empty pool.  The receipt contains argv, exit code,
duration, and JSON shape only; stdout/stderr and lease contents are not
published.

The final receipt includes `one.attempts`/`two.attempts` and a separate run
receipt for every requested loop.  A cache stage, when supplied, is copied
into each scenario's private `ios-cache` directory through
`stage_read_only_cache`; a cache hit never makes an unready pool eligible.

Example (after reviewing the pinned docs):

```sh
python3 scripts/x86sim_pool_probe.py \
  --cli "$X86SIM" \
  --upstream "$UPSTREAM_CHECKOUT" \
  --root "$pool_root" \
  --count 1
```

This is a diagnostic pool evaluation, not a fresh qualification pass.  Keep
the existing namespace preflight, host reserve, one-device admission, cleanup,
and 300-consecutive-fresh gate authoritative.
The [recorded Linux trial](evidence/2026-12-21-waves/ios-pool-attempts.json)
passed host admission but failed the isolated Darling namespace preflight.
The two-member test uses a simulated engine and has no live qualification.

