# Authenticated guest package snapshot

The guest package set is resolved on native Linux ARM64 in the
`Authenticated guest package proposal` workflow. It starts from Alpine 3.22.8's
minirootfs with its shipped APK signing keys, checks the pinned archive SHA-256,
and asks Alpine's native `apk update` to authenticate the official v3.22
repository indexes. It uses `apk fetch --recursive --url` to list sources and a separate recursive fetch to download the eight
requested roots and their complete dependency closure, and performs an offline
`apk add --no-network` into the pinned base root with an empty repository file. That
native install checks package signatures and dependency satisfiability.

The workflow uploads a proposal `packages.lock.json`, a short summary, and
`index-proof.json` containing the pinned base source/hash and each authenticated
index source, filename, and SHA-256. A passing workflow creates an authenticated
package snapshot proposal only. It does not build a kernel, create a bootable
guest, or claim boot validation. The generated proposal is an artifact and does
not edit the repository or claim to be a reviewed lock.

## Current authenticated snapshot

`runtime/microvm/packages.lock.json` preserves the unaltered 133-package proposal
from [native ARM64 run 50919943486](https://github.com/edufelip/ashnazg/actions/runs/50919943486)
on source `4f4822bffc6b6b840c967f795d38d6f46b6c1f60`. Its SHA-256 is
`78b4b4c11d65f3446e5b584b4c943ca82e2fe279e956159d762ff46a71c46cce`.
The run authenticated both repository indexes and completed the offline signed
installation. An independent portable fetch also verified every locked APK
against its recorded size, SHA-256, and `.PKGINFO` identity. Raw summary and index evidence are retained under
`docs/evidence/guest-packages-50919943486/`. This snapshot unblocks the guest build;
it does not establish a successful kernel build or VM boot.

It replaces the snapshot from [run 43749525239](https://github.com/edufelip/ashnazg/actions/runs/43749525239),
whose evidence stays under `docs/evidence/guest-packages-43749525239/`. Alpine
removes superseded package files from its v3.22 repositories, so an older lock
stops downloading and the guest build fails with HTTP 404. Run the proposal
workflow again when that happens.

`runtime/microvm/sources.lock.json` describes this snapshot. A test in `Quality`
checks that binding, and the release source sidecar refuses a package lock whose
sources have not been collected. Collect them again in the pull request that
changes the package lock. Its own guest build supplies the artifact, even while
that test fails. Wait for that build to finish before pushing again, because a
new push cancels it.

## Collect the package sources

The repository has no collection script. The current source lock was collected
against the guest from [run 51637958798](https://github.com/edufelip/ashnazg/actions/runs/51637958798)
with these rules:

- **Groups:** `runtime-components.json` in the guest artifact gives the installed
  packages, their origins and their `aports` commits.
- **Recipes:** every file in the origin's `aports` directory at that commit.
- **Sources:** every remote file in the recipe's `source`, downloaded from
  `distfiles.alpinelinux.org` and checked against the recipe's SHA-512.
- **Notices:** three searches, all ignoring case. They find candidates and do not
  establish that the notices are complete.
  - Archive members and single-file sources whose file name has `license`,
    `licence`, `copying`, `copyright`, `notice` or `authors` with no letter or
    digit next to it.
  - Archive members in a licence directory such as `LICENSES/`. In this snapshot
    the name search already finds all of them.
  - Recipe files whose text contains `copyright` or `licensed under`.
- **Order:** groups by origin. Within a group, recipe files by name, then sources
  by name, then the members of each archive in archive order. Notice candidates
  are numbered in that order.
- **Source fields:** `url` is
  `https://distfiles.alpinelinux.org/distfiles/v3.22/` plus the file name.
  `initial_url` is the recipe's own URL without its query string, and
  `initial_url_status` is its HTTP error, or `null`.
- **Recipe fields:** for a changed group, `declared_sha512` is the value in the
  APKBUILD and `declared_sha512_status` is `declared in the pinned APKBUILD`. A
  file the APKBUILD does not list has `null` and `not declared in the pinned
  APKBUILD`. Copy the shape of the other fields from an existing record.
- **Recomputed:** `expected`, `collected_from`, `package_inputs` and the counts in
  `notice_evidence`.
- **Carried over:** `archive_free_groups` and `notice_empty_groups`. Review them if
  an origin in them changes, or if a changed origin has no remote source or no
  notice candidate.
- **Also carried over:** `supplements`. They hold the MIT text for groups that
  declare it but ship no licence file, and curl's licence for `mk-ca-bundle.pl` in
  `ca-certificates`. Review them whenever `notice_empty_groups` or one of its
  origins changes.

`docs/evidence/runtime-source-collection-fc6a9e0/receipt.json` records what
changed and how the result was checked. Before accepting a new lock, build the
sidecar from the guest artifact, which `Quality` keeps for 14 days. Pointing
`--input-dir` at a new, empty directory makes it download every input again and
check it. The unpacked guest needs about 4.5 GB:

```sh
W=artifacts/source-collection  # artifacts/ is ignored by Git
mkdir -p "$W/guest-assets" "$W/empty-cache"
gh run download QUALITY_RUN_ID --name microvm-linux-arm64-FULL_GUEST_COMMIT --dir "$W/guest-build"
(cd "$W/guest-build" && sha256sum --check microvm-assets.tar.xz.sha256)
tar -xJf "$W/guest-build/microvm-assets.tar.xz" -C "$W/guest-assets"
cargo vendor --locked "$W/vendor"
python3 scripts/runtime_sources.py --assets "$W/guest-assets" --repo-root . \
  --rust-vendor "$W/vendor" --input-dir "$W/empty-cache" \
  --source-sha FULL_GUEST_COMMIT --output "$W/runtime-sources.tar.xz"
```

## Use a reviewed lock

After maintainers review and add the generated lock to the repository, fetch its
exact APK bytes into a fresh directory and verify them later with:

```sh
python3 scripts/guest_packages.py fetch \
  --lock packages.lock.json \
  --output-dir /tmp/guest-apks

python3 scripts/guest_packages.py verify \
  --lock packages.lock.json \
  --directory /tmp/guest-apks
```

The lock records the actual package name, version, architecture, official
download URL, filename, byte size, and SHA-256 taken from the fetched APK and
its `.PKGINFO` control stream. `fetch` accepts only official HTTPS Alpine v3.22
ARM64 package URLs, refuses redirects, checks the exact size/hash and package
identity, and writes only into an empty directory. `verify` rejects missing,
extra, nested, symlinked, or modified APK files. Neither operation trusts
arbitrary package URLs or supports `--allow-untrusted`.

The lock contains filenames and hashes rather than APK payloads, so normal
source control need not redistribute the APK closure. Consumers download the
same bytes from their recorded official immutable package filenames and verify
them against the reviewed lock before use.

## Bootstrap boundary

`bootstrap --output-dir DIR` is intentionally limited to root on native Linux
aarch64 while `GITHUB_ACTIONS=true`. It owns a fresh temporary root filesystem
through Python's temporary-directory lifecycle; it does not remove a caller
selected path. On macOS, use the portable `fetch` and `verify` commands against
a reviewed lock. Do not infer APKINDEX authentication from an unauthenticated
macOS package-manager run.
