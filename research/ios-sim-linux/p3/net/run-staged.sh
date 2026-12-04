#!/usr/bin/env bash
# run-staged.sh <label> <binary> [args...]
#
# Copies a3/local-darling to a throwaway tree on NVMe, replaces ONLY
# libsystem_kernel.dylib with p3/net/build/libsystem_kernel.dylib, and runs one
# probe in a headless Darling container on that tree. Serialized by the shared
# run lock; the staged tree and the fresh prefix are removed on exit.
set -u
ulimit -c 0
R="${R:-$(cd "$(dirname "$0")/../.." && pwd)}"
W=$R/p3/net
RT=$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot
label="${1:?label}"; shift
bin="${1:?binary}"; shift
[[ "$label" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "invalid label" >&2; exit 64; }
out="$W/runs/$label"
mkdir -p "$out" "$out/tmp" /mnt/nvme-work/ios-sim-linux-tmp/p3

exec 9>"$R/a5/darling-run.lock"
flock 9
echo "lock acquired: $(date -Is)"
printf 'pgrep -x darlingserver before -> %s\n' "$(pgrep -x darlingserver | wc -l)"

stage="$(mktemp -d /mnt/nvme-work/ios-sim-linux-tmp/p3/pfroute-stage-XXXXXX)"
cp -a "$R/a3/local-darling/." "$stage/"
cp "$W/build/libsystem_kernel.dylib" "$stage/libexec/darling/usr/lib/system/libsystem_kernel.dylib"
launcher="$stage/bin/darling"
prefix="$(mktemp -d /mnt/nvme-work/ios-sim-linux-tmp/p3/pfroute-prefix-XXXXXX)"
base=(env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$prefix" DARLING_ROOTLESS=1
      DSERVER_INIT=/usr/libexec/shellspawn TMPDIR="$out/tmp")
cleanup() {
  timeout --kill-after=2s 20s "${base[@]}" "$launcher" shutdown </dev/null > "$out/shutdown.log" 2>&1
  printf 'shutdown exit=%s\n' "$?" | tee -a "$out/run.txt"
  rm -rf "$prefix" "$prefix.workdir" "$stage" "$stage.workdir"
  printf 'staged tree removed: %s\n' "$stage" | tee -a "$out/run.txt"
  printf 'pgrep -x darlingserver after shutdown -> %s\n' "$(pgrep -x darlingserver | wc -l)" | tee -a "$out/run.txt"
}
trap cleanup EXIT

date -Is | tee "$out/run.txt"
sha256sum "$stage/libexec/darling/usr/lib/system/libsystem_kernel.dylib" | tee -a "$out/run.txt"
start=$(date +%s.%N)
timeout --kill-after=3s 180s "${base[@]}" DYLD_ROOT_PATH="/Volumes/SystemRoot$RT" \
  "$launcher" exec "$bin" "$@" </dev/null > "$out/probe.stdout" 2> "$out/probe.stderr"
status=$?
end=$(date +%s.%N)
printf '%s\n' "$status" > "$out/probe.exit"
printf 'probe exit=%s wall=%.2fs\n' "$status" "$(echo "$end - $start" | bc)" | tee -a "$out/run.txt"

echo "===== stdout ====="
cat "$out/probe.stdout"
echo "===== stderr ====="
cat "$out/probe.stderr"
echo "===== end of probe run $label ====="
