# Shared iOS/x86Sim cache policy

The shared cache is an immutable input.  `CACHE.json` must contain exactly:

`source_sha`, `lockfile_digest`, `toolchain`, `platform`, `x86sim_version`, and
an `artifacts` mapping of safe file names to SHA-256 digests.

`scripts.ios_cache_policy.stage_read_only_cache` verifies ownership, directory
mode, marker identity, regular no-follow files, and artifact digests.  Each
session stages into a new mode `0700` private directory and writes files mode
`0600`.  It checks the source identity before and after every 64 KiB copy, so a
source mutation fails rather than producing a partial cache hit.  Signing
material, credentials, device data, and logs are not cache entries.

The returned `private_sha256` covers every staged file, including
`CACHE.json`, in sorted-name order.  A second session may stage the same marker
and artifacts into a different private directory; changing one session's
private copy must not change the shared bytes or the later session's copy.  The
focused tests exercise that flow with disposable directories and assert the
shared artifact digest before and after both stages.

A cache hit never bypasses host admission, Darling namespace checks, reserve,
fresh/reuse mode gates, or cleanup.  If a safe read-only bind is unavailable,
copying into the private upper directory is the explicit fallback; a writable
shared path is never used.

