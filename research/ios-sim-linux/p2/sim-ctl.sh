#!/usr/bin/env bash
# p2/sim-ctl.sh - act on an already booted p2/run-sim.sh session without booting anything:
# install/relaunch an app, terminate it, or reset its data container. Reads the warm-session
# descriptor p2/run/session.env so repeated test runs skip the ~2 minute cold boot.
set -u

R="${R:-$(cd "$(dirname "$0")/.." && pwd)}"
LAUNCHER_ROOT="${LAUNCHER_ROOT:-$R/a3/local-darling}"
launcher="$LAUNCHER_ROOT/bin/darling"
simspawn_bin="$R/a5/launchd-sim/probe/simspawn.macos.x86_64"
tool_host="$R/p2/bin/a5-launch-fast.iossim.x86_64"
host_rt="$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot"
guest_rt="/Volumes/SystemRoot$host_rt"
session_env="$R/p2/run/session.env"
APP_TIMEOUT="${APP_TIMEOUT:-300}"   # a5-launch-fast install + launch
TERM_GRACE="${TERM_GRACE:-2}"       # seconds between SIGTERM and SIGKILL
shopt -s nullglob

usage() {
    cat <<EOF
Usage: p2/sim-ctl.sh <command> [args]

Act on the warm simulator session started by p2/run-sim.sh (reads $session_env).
Never boots, never tears down the session.

Commands:
  status                 Show label, device, port, viewer URL and 'ctl.py status' JSON.
  install <App.app>      Install and launch an app bundle; prints elapsed time.
  terminate <bundle_id>  SIGTERM the guest app host (SIGKILL after ${TERM_GRACE}s if needed).
                         SpringBoard, backboardd and launchd_sim are never touched.
  reset <App.app>        Terminate the app, delete its data container, install+launch it fresh.

Options:
  -h, --help             Show this help.

Environment: R (repo root), LAUNCHER_ROOT, APP_TIMEOUT (positive integer seconds, default 300), TERM_GRACE.
EOF
}

die() { printf 'sim-ctl: %s\n' "$*" >&2; exit 1; }

elapsed_since() {  # $1 = start in ns -> "12.34"
    awk -v s="$1" -v e="$(date +%s%N)" 'BEGIN { printf "%.2f", (e - s) / 1e9 }'
}

plist_value() {  # $1 = plist path, $2 = key
    python3 -I - "$1" "$2" <<'PY'
import plistlib, sys
try:
    with open(sys.argv[1], "rb") as handle:
        value = plistlib.load(handle).get(sys.argv[2], "")
except Exception:
    value = ""
print(value if isinstance(value, str) else "")
PY
}

session() {  # load the warm-session descriptor and derive the run-sim.sh paths
    [ -f "$session_env" ] || die "no warm session: $session_env is missing (start p2/run-sim.sh first)"
    # shellcheck disable=SC1090
    . "$session_env" || die "cannot read $session_env"
    local key
    for key in LABEL PREFIX DEVICE SVC OUT HOST PORT MDNS_LOG FB_SHM HID_PIPE; do
        [ -n "${!key:-}" ] || die "$session_env lacks $key (stale descriptor?)"
    done
    dev="$R/a5/app-launch/simdevice/$DEVICE"
    [ -d "$dev" ] || die "device clone is gone: $dev (session not running?)"
    w="${SESSION_ROOT:-${W:-/mnt/nvme-work/ios-sim-linux-tmp/screen/session-root}}"
    asuser="$w/build/asuser501"
    lc="$guest_rt/bin/launchctl"
    base=(env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$PREFIX" DARLING_ROOTLESS=1 \
        TMPDIR="$w/tmp" DSERVER_LOG_LEVEL=error DSERVER_LOG_CATEGORIES=process)
}

guest_envargs() {  # same simenv / envargs pattern as p2/run-sim.sh
    local line index
    mapfile -t simenv < <(python3 -I "$R/a8/tools/sim-env-sv5.py" "$DEVICE")
    [ "${#simenv[@]}" -gt 0 ] || die "sim-env-sv5.py produced no environment for $DEVICE"
    for index in "${!simenv[@]}"; do
        case "${simenv[$index]}" in
            SFB_DUMP_DIR=*) simenv[$index]="SFB_DUMP_DIR=/Volumes/SystemRoot$OUT/dumps" ;;
            SFB_NULL_LOG=*) simenv[$index]="SFB_NULL_LOG=/Volumes/SystemRoot$OUT/sfb-null-calls.txt" ;;
        esac
    done
    envargs=()
    for line in "${simenv[@]}"; do envargs+=(--env "$line"); done
}

install_app() {  # $1 = App.app
    local app="$1" bundle_id started rc
    [ -d "$app" ] || die "app bundle not found: $app"
    app="$(cd "$app" && pwd)" || die "cannot resolve app bundle: $1"
    bundle_id=$(plist_value "$app/Info.plist" CFBundleIdentifier)
    [ -n "$bundle_id" ] || die "cannot read CFBundleIdentifier from $app/Info.plist"
    guest_envargs
    mkdir -p "$dev/data/tmp" || die "cannot create $dev/data/tmp"
    rm -f "$dev/data/tmp/p2-probe.txt"
    echo "installing and launching $bundle_id from $app..."
    started=$(date +%s%N)
    timeout --foreground --kill-after=3s "${APP_TIMEOUT}s" "${base[@]}" "$launcher" exec "$asuser" \
        "/Volumes/SystemRoot$simspawn_bin" "$SVC" "${envargs[@]}" -- \
        "$lc" asuser 501 "/Volumes/SystemRoot$tool_host" "/Volumes/SystemRoot$app" "$bundle_id" \
        "/Volumes/SystemRoot$dev/data/tmp/p2-probe.txt" 1 "$guest_rt" "/Volumes/SystemRoot$dev/data" \
        </dev/null > "$OUT/tool.stdout" 2> "$OUT/tool.stderr"
    rc=$?
    grep -a -E 'install ok|A5_LAUNCH' "$OUT/tool.stdout" | tail -2 | sed 's/^/  /'
    printf 'install+launch %s exit=%s in %ss\n' "$bundle_id" "$rc" "$(elapsed_since "$started")"
    [ "$rc" -eq 0 ] || die "install/launch failed; see $OUT/tool.stdout and $OUT/tool.stderr"
}

installed_executable() {  # $1 = bundle id -> CFBundleExecutable of the installed copy
    local id="$1" info
    for info in "$dev"/data/Containers/Bundle/Application/*/*.app/Info.plist; do
        [ "$(plist_value "$info" CFBundleIdentifier)" = "$id" ] || continue
        plist_value "$info" CFBundleExecutable
        return 0
    done
}

app_pids() {  # $1 = bundle id, $2 = executable name (optional) -> guest app host pids
    # argv[0] must be the app binary under this device, so installer shells that merely
    # mention the app are never matched. shortcut: paths with spaces do not match; these
    # bundle paths never contain spaces.
    local id="$1" exe="$2" path cmdline argv0
    for path in /proc/[0-9]*; do
        [ -r "$path/cmdline" ] || continue
        cmdline=$(tr '\0' ' ' 2>/dev/null < "$path/cmdline") || continue
        # never signal the boot daemons, the installer or this tool's own helpers
        case "$cmdline" in
            *SpringBoard*|*backboardd*|*launchd_sim*|*launchctl*|*a5-launch-fast*|*simspawn*) continue ;;
        esac
        case "$cmdline" in *"$DEVICE"*) ;; *) continue ;; esac
        argv0="${cmdline%% *}"
        case "$argv0" in *"/$id") printf '%s\n' "${path#/proc/}"; continue ;; esac
        [ -n "$exe" ] || continue
        case "$argv0" in *"/$exe") printf '%s\n' "${path#/proc/}";; esac
    done
}

terminate_app() {  # $1 = bundle id
    local id="$1" exe started pids=()
    [ -n "$id" ] || die "terminate needs a bundle id"
    exe=$(installed_executable "$id")
    mapfile -t pids < <(app_pids "$id" "$exe")
    if [ "${#pids[@]}" -eq 0 ]; then
        echo "not running: $id"
        return 0
    fi
    echo "terminating $id (pids ${pids[*]})..."
    kill -TERM "${pids[@]}" 2>/dev/null
    started=$(date +%s%N)
    while :; do
        mapfile -t pids < <(app_pids "$id" "$exe")
        [ "${#pids[@]}" -eq 0 ] && { echo "terminated $id in $(elapsed_since "$started")s"; return 0; }
        [ $(( ($(date +%s%N) - started) / 1000000 )) -ge $(( TERM_GRACE * 1000 )) ] && break
        sleep 0.1
    done
    echo "still running after ${TERM_GRACE}s; sending KILL to ${pids[*]}"
    kill -KILL "${pids[@]}" 2>/dev/null
    sleep 0.2
    mapfile -t pids < <(app_pids "$id" "$exe")
    [ "${#pids[@]}" -eq 0 ] || die "could not kill pid(s) ${pids[*]}"
    echo "killed $id"
}

reset_app() {  # $1 = App.app
    local app="$1" id container removed=0
    [ -d "$app" ] || die "app bundle not found: $app"
    app="$(cd "$app" && pwd)" || die "cannot resolve app bundle: $1"
    id=$(plist_value "$app/Info.plist" CFBundleIdentifier)
    [ -n "$id" ] || die "cannot read CFBundleIdentifier from $app/Info.plist"
    terminate_app "$id"
    while IFS= read -r container; do
        [ -n "$container" ] || continue
        rm -rf "$container" && removed=$((removed + 1))
    done < <(python3 -I - "$dev/data/Containers/Data/Application" "$id" <<'PY'
import os, plistlib, sys
root, want = sys.argv[1], sys.argv[2]
try:
    names = sorted(os.listdir(root))
except OSError:
    names = []
for name in names:
    path = os.path.join(root, name)
    meta = os.path.join(path, ".com.apple.mobile_container_manager.metadata.plist")
    try:
        with open(meta, "rb") as handle:
            data = plistlib.load(handle)
    except Exception:
        continue
    if data.get("MCMMetadataIdentifier") == want:
        print(path)
PY
    )
    echo "reset $id: removed $removed data container(s)"
    install_app "$app"
}

show_status() {
    printf 'label  : %s\n' "$LABEL"
    printf 'device : %s\n' "$DEVICE"
    printf 'port   : %s\n' "$PORT"
    printf 'viewer : http://%s:%s/\n' "$HOST" "$PORT"
    printf 'logs   : %s\n' "$OUT"
    printf 'prefix : %s\n' "$PREFIX"
    python3 "$R/p2/live-display/ctl.py" --shm "$FB_SHM" --hid-pipe "$HID_PIPE" \
        --url "http://$HOST:$PORT" status
}

command="${1:-}"
[ "$#" -gt 0 ] && shift
# Validate before reset can stop the app or remove its data.
if [[ "$command" == install || "$command" == reset ]]; then
    [[ "$APP_TIMEOUT" =~ ^[1-9][0-9]*$ ]] || die "invalid APP_TIMEOUT '$APP_TIMEOUT' (positive integer seconds)"
fi
case "$command" in
    -h|--help|help) usage ;;
    status) session; show_status ;;
    install)
        [ "$#" -ge 1 ] || die "usage: sim-ctl.sh install <App.app>"
        session; install_app "$1" ;;
    terminate)
        [ "$#" -ge 1 ] || die "usage: sim-ctl.sh terminate <bundle_id>"
        session; terminate_app "$1" ;;
    reset)
        [ "$#" -ge 1 ] || die "usage: sim-ctl.sh reset <App.app>"
        session; reset_app "$1" ;;
    '') usage >&2; die "missing subcommand" ;;
    *) usage >&2; die "unknown subcommand: $command" ;;
esac
