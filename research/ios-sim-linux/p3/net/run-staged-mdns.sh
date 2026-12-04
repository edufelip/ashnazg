#!/usr/bin/env bash
# run-staged-mdns.sh <label> <binary> [args...]
#
# Stages a3/local-darling to a throwaway NVMe tree, replaces ONLY
# libsystem_kernel.dylib with p3/net/build/libsystem_kernel.dylib, points the
# guest at mdns_shim.py on a host UDS (both /var/run and /private/var/run), and
# runs each given guest binary under the shared run lock. Everything is removed
# on exit. KQDEBUG=1 adds libkqueue debug output on stderr.
set -u
ulimit -c 0
R="${R:-$(cd "$(dirname "$0")/../.." && pwd)}"
W=$R/p3/net
RT=$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot
label="${1:?label}"; shift
[[ "$label" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "invalid label" >&2; exit 64; }
bin="${1:?binary}"; shift
out="$W/runs/$label"
mkdir -p "$out" "$out/tmp" /mnt/nvme-work/ios-sim-linux-tmp/p3

exec 9>"$R/a5/darling-run.lock"
flock 9
date -Is | tee "$out/run.txt"
printf 'lock acquired, pgrep -x darlingserver before -> %s\n' "$(pgrep -x darlingserver | wc -l)" | tee -a "$out/run.txt"

# Everything cleanup() touches starts empty, and the trap is installed before
# anything is created, so an early exit (failed copy, shim never up) still
# removes what exists and stops the shim.
stage="" prefix="" shim_pid=""
sock="$W/mDNSResponder.sock"
base=()
cleanup() {
  if [[ -n "$stage" && ${#base[@]} -gt 0 ]]; then
    timeout --kill-after=2s 20s "${base[@]}" "$stage/bin/darling" shutdown </dev/null >"$out/shutdown.log" 2>&1
    printf 'shutdown exit=%s\n' "$?" | tee -a "$out/run.txt"
  fi
  if [[ -n "$shim_pid" ]]; then
    kill "$shim_pid" 2>/dev/null; wait "$shim_pid" 2>/dev/null
  fi
  rm -f "$sock"
  [[ -n "$prefix" ]] && rm -rf "$prefix" "$prefix.workdir"
  [[ -n "$stage" ]] && rm -rf "$stage" "$stage.workdir"
  printf 'prefix removed: %s\n' "${prefix:-<none>}" | tee -a "$out/run.txt"
  printf 'socket present after cleanup -> %s\n' "$([[ -e "$sock" ]] && echo yes || echo no)" | tee -a "$out/run.txt"
  # The exact shim this run started, not any mdns_shim.py on the host.
  printf 'mdns_shim pid %s running after cleanup -> %s\n' "${shim_pid:-<none>}" \
    "$([[ -n "$shim_pid" ]] && kill -0 "$shim_pid" 2>/dev/null && echo yes || echo no)" | tee -a "$out/run.txt"
  printf 'pgrep -x darlingserver after shutdown -> %s\n' "$(pgrep -x darlingserver | wc -l)" | tee -a "$out/run.txt"
}
trap cleanup EXIT

stage="$(mktemp -d /mnt/nvme-work/ios-sim-linux-tmp/p3/netfix-stage-XXXXXX)" || exit 1
cp -a "$R/a3/local-darling/." "$stage/" || exit 1
cp "${DYLIB:-$W/build/libsystem_kernel.dylib}" "$stage/libexec/darling/usr/lib/system/libsystem_kernel.dylib" || exit 1
prefix="$(mktemp -d /mnt/nvme-work/ios-sim-linux-tmp/p3/netfix-prefix-XXXXXX)" || exit 1

rm -f "$sock"
python3 "$W/mdns_shim.py" --socket "$sock" --verbose >"$out/shim.log" 2>&1 &
shim_pid=$!
for _ in $(seq 200); do
  [[ -S "$sock" ]] && break
  kill -0 "$shim_pid" 2>/dev/null || break
  sleep 0.05
done
if [[ -S "$sock" ]] && kill -0 "$shim_pid" 2>/dev/null; then
  printf 'shim pid=%s socket=%s up=yes\n' "$shim_pid" "$sock" | tee -a "$out/run.txt"
else
  printf 'shim pid=%s socket=%s up=no; see %s\n' "$shim_pid" "$sock" "$out/shim.log" | tee -a "$out/run.txt" >&2
  exit 1
fi

base=(env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$prefix" DARLING_ROOTLESS=1
      DSERVER_INIT=/usr/libexec/shellspawn TMPDIR="$out/tmp"
      DNSSD_UDS_PATH=/var/run/mDNSResponder)
if [ "${KQDEBUG:-0}" = 1 ]; then
  base+=(KQUEUE_DEBUG=1 KQUEUE_DEBUG_STDERR=1)
fi

sha256sum "$stage/libexec/darling/usr/lib/system/libsystem_kernel.dylib" | tee -a "$out/run.txt"

# First exec materialises the prefix layout, then the guest-visible symlink.
"${base[@]}" DYLD_ROOT_PATH="/Volumes/SystemRoot$RT" "$stage/bin/darling" exec /usr/bin/clear \
  </dev/null >"$out/first-exec.log" 2>&1
printf 'first exec (/usr/bin/clear) exit=%s\n' "$?" | tee -a "$out/run.txt"
mkdir -p "$prefix/var/run" "$prefix/private/var/run"
ln -sfn "/Volumes/SystemRoot$sock" "$prefix/var/run/mDNSResponder"
ln -sfn "/Volumes/SystemRoot$sock" "$prefix/private/var/run/mDNSResponder"
ls -l "$prefix/var/run/mDNSResponder" "$prefix/private/var/run/mDNSResponder" | tee -a "$out/run.txt"

start=$(date +%s.%N)
timeout --kill-after=3s 240s "${base[@]}" DYLD_ROOT_PATH="/Volumes/SystemRoot$RT" \
  "$stage/bin/darling" exec "$bin" "$@" </dev/null >"$out/probe.stdout" 2>"$out/probe.stderr"
status=$?
end=$(date +%s.%N)
printf 'run (%s %s) exit=%s wall=%.2fs\n' "$bin" "$*" "$status" "$(echo "$end - $start" | bc)" | tee -a "$out/run.txt"

echo "===== stdout ====="
cat "$out/probe.stdout"
echo "===== stderr (tail 60) ====="
tail -60 "$out/probe.stderr"
echo "===== end of run $label ====="
