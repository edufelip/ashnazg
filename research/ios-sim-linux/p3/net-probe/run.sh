#!/usr/bin/env bash
# run.sh [label]: run build/netprobe-ios once under flock a5/darling-run.lock in a throwaway
# Darling prefix on NVMe, with the iOS 26.5 RuntimeRoot as DYLD_ROOT_PATH. Shuts Darling down,
# removes the prefix, and verifies no darlingserver survives. Output: runs/<label>/
set -u
R="${R:-$(cd "$(dirname "$0")/../.." && pwd)}"
W=$R/p3/net-probe
RT=$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot
LAUNCHER=$R/a3/local-darling/bin/darling
label="${1:-probe1}"
[[ "$label" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "invalid label" >&2; exit 64; }
out="$W/runs/$label"
mkdir -p "$out" "$out/tmp" /mnt/nvme-work/ios-sim-linux-tmp/p3

exec 9>"$R/a5/darling-run.lock"
flock 9
echo "lock acquired: $(date -Is)"

prefix=$(mktemp -d /mnt/nvme-work/ios-sim-linux-tmp/p3/netprobe-XXXXXX)
base=(env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$prefix" DARLING_ROOTLESS=1
      DSERVER_INIT=/usr/libexec/shellspawn TMPDIR="$out/tmp")
cleanup() {
  timeout --kill-after=2s 20s "${base[@]}" "$LAUNCHER" shutdown </dev/null >"$out/shutdown.log" 2>&1
  printf 'shutdown exit=%s\n' "$?" | tee -a "$out/shutdown.log"
  rm -rf "$prefix" "$prefix.workdir"
  printf 'prefix removed: %s\n' "$prefix" | tee -a "$out/run.txt"
  n=$(pgrep -x darlingserver | wc -l)
  printf 'pgrep -x darlingserver after shutdown -> %s\n' "$n" | tee -a "$out/run.txt"
}
trap cleanup EXIT

date -Is | tee "$out/run.txt"
sha256sum "$R/a3/local-darling/libexec/darling/usr/lib/system/libsystem_kernel.dylib" | tee -a "$out/run.txt"
start=$(date +%s.%N)
timeout --kill-after=3s 180s "${base[@]}" \
  DYLD_ROOT_PATH="/Volumes/SystemRoot$RT" \
  "$LAUNCHER" exec "$W/build/netprobe-ios" </dev/null >"$out/probe.stdout" 2>"$out/probe.stderr"
status=$?
end=$(date +%s.%N)
printf '%s\n' "$status" >"$out/probe.exit"
printf 'probe exit=%s wall=%.2fs\n' "$status" "$(echo "$end - $start" | bc)" | tee -a "$out/run.txt"

echo "===== stdout ====="
cat "$out/probe.stdout"
echo "===== stderr ====="
cat "$out/probe.stderr"
echo "===== end of probe run $label ====="
