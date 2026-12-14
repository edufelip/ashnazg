#!/usr/bin/env bash
# Build a private, opt-in launcher from the pinned upstream source. Keep
# upstream, the extracted release and the installed runtime unchanged.
set -euo pipefail
umask 077
root=${X86SIM_TRIAL_ROOT:?set private root}
source_repo=${1:-$root/upstream}
pin=46efe482e14ee0fe6d28aa325ed415954b0d06b6
[[ $root == /* && -O $root && ! -L $root && $(stat -c %a "$root") == 700 ]]
[[ ! -e $root/resolver-v1 && ! -L $root/resolver-v1 ]]
base=$root/release/squashfs-root
printf '52c328a1e7d4c10bfb70edf0c369e38ef1ad83eb850308a1e8b87b25b124befc  %s\n' "$base/AppRun" | sha256sum -c -
stage=$(mktemp -d "$root/resolver-build.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
mkdir "$stage/source" "$stage/package"
git -C "$source_repo" archive "$pin" tools/launcher tools/dev cli/libexec/arm64/features-def.json \
  build/release/x86sim.desktop build/release/x86sim.png | tar xf - -C "$stage/source"
core="$stage/source/tools/launcher/core"
cp "$(dirname "$0")/guest_dns.rs" "$core/src/services/"
printf '\nmod guest_dns;\n' >> "$core/src/services/mod.rs"
python3 - "$core/src/services/mdns.rs" "$base/AppRun" "$stage/package/AppRun" <<'PY'
from pathlib import Path
import sys
module, original, app = map(Path, sys.argv[1:])
s = module.read_text()
def replace_once(s, old, new):
    if s.count(old) != 1:
        sys.exit("upstream integration point changed")
    return s.replace(old, new)
s = replace_once(s, "let recs = lookup(&host, t);",
    "let recs = super::guest_dns::cached(&host, t).or_else(|| lookup(&host, t));")
s = replace_once(s, "let l = UnixListener::bind(path)?;",
    "let l = UnixListener::bind(path)?;\n    if let Some(c) = conf() { super::guest_dns::start(c); }")
module.write_text(s)
app.write_text(replace_once(original.read_text(), 'B=$APP/tools/launcher/target/release', 'B=$HERE'))
PY
# Use the existing runtime payload with the newly built CLI only.
ln -s "$base/usr" "$stage/package/usr"
chmod 700 "$stage/package/AppRun"
(
  cd "$stage/source/tools/launcher"
  export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$stage/target}"
  cargo test --locked --release -p x86sim-core --lib -j 4 services::guest_dns::tests
  cargo build --locked --release -p x86sim-core --bin x86sim -j 4
  install -m700 "$CARGO_TARGET_DIR/release/x86sim" "$stage/package/x86sim"
)
(
  cd "$stage/package"
  printf '%s\n' "$pin" > UPSTREAM
  sha256sum AppRun x86sim UPSTREAM > SHA256SUMS
)
mv -Tn "$stage/package" "$root/resolver-v1"
[[ ! -e $stage/package ]]
