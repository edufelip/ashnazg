#!/usr/bin/env bash
# run-staged.sh <tree-root> <label> <binary>: runs one probe binary in a headless Darling container on the given tree.
# Prefix stays on NVMe, output in runs/<label>/, container shut down on exit.
set -u
ulimit -c 0
R="${R:-$(cd "$(dirname "$0")/../.." && pwd)}"
W=$R/p2/mk-timer-probe
tree="${1:?tree root}"; label="${2:?label}"; bin="${3:?binary}"
[[ "$label" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "invalid label" >&2; exit 64; }
out="$W/runs/$label"; mkdir -p "$out" "$out/tmp"
launcher="$tree/bin/darling"
RT="$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot"
lock="$R/a5/darling-run.lock"
exec 9>"$lock" || { echo "cannot open run lock: $lock" >&2; exit 1; }
flock -n 9 || { echo "another Darling session holds $lock" >&2; exit 75; }
tmp_root=/mnt/nvme-work/ios-sim-linux-tmp/p2
mkdir -p "$tmp_root" || { echo "cannot create $tmp_root" >&2; exit 1; }
prefix="$(mktemp -d "$tmp_root/mktimer-fix-XXXXXX")" || { echo "mktemp failed" >&2; exit 1; }
base=(env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$prefix" DARLING_ROOTLESS=1
      DSERVER_INIT=/usr/libexec/shellspawn TMPDIR="$out/tmp")
cleanup() {
  [ -n "$prefix" ] || return 0
  timeout --kill-after=2s 20s "${base[@]}" "$launcher" shutdown </dev/null > "$out/shutdown.log" 2>&1 9>&-
  printf 'shutdown exit=%s\n' "$?"
  rm -rf "$prefix" "$prefix.workdir"
}
trap cleanup EXIT
date -Is
sha256sum "$tree/libexec/darling/usr/lib/system/libsystem_kernel.dylib" > "$out/dylib.sha256"
start=$(date +%s.%N)
extra=()
[ -n "${USE_RUNTIME:-}" ] && extra=(DYLD_ROOT_PATH="/Volumes/SystemRoot$RT")
timeout --kill-after=3s 120s "${base[@]}" "${extra[@]}" \
  "$launcher" exec "$bin" </dev/null > "$out/probe.stdout" 2> "$out/probe.stderr" 9>&-
status=$?
end=$(date +%s.%N)
printf '%s\n' "$status" > "$out/probe.exit"
printf 'probe exit=%s wall=%.2fs\n' "$status" "$(echo "$end - $start" | bc)"
