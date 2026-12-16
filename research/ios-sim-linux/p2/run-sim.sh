#!/usr/bin/env bash
# p2/run-sim.sh - one persistent, interactive simulator session: boot Darling, serve the live
# display, install/launch an app, then shut everything down cleanly on Ctrl+C.
# Boot sequence is the proven one from p2/live-display/tools/session-p2-tap.sh without the
# scripted tap / gdb / crash-dump harness. Never boots more than one Darling session: the run
# lock, the p2/run shm files and the s2-<label> device clone are all single-owner.
set -u

R="${R:-$(cd "$(dirname "$0")/.." && pwd)}"
LD="$R/p2/live-display"
OUT_ROOT="${M_OUT:-/mnt/nvme-work/ios-sim-linux-tmp/p2}"
W="${W:-/mnt/nvme-work/ios-sim-linux-tmp/screen/session-root}"
LAUNCHER_ROOT="${LAUNCHER_ROOT:-$R/a3/local-darling}"
launcher="$LAUNCHER_ROOT/bin/darling"
asuser="$W/build/asuser501"
simspawn_bin="$R/a5/launchd-sim/probe/simspawn.macos.x86_64"
notify_probe="$R/a5/wl-knotes/probe/notify-probe.iossim.x86_64"
tool_host="$R/p2/bin/a5-launch-fast.iossim.x86_64"
host_rt="$R/iOS-26.5-universal.simruntime/Contents/Resources/RuntimeRoot"
guest_rt="/Volumes/SystemRoot$host_rt"
boot_control="$R/a2/hello_macos_x86_64"
lock="$R/a5/darling-run.lock"
run_dir="$R/p2/run"
fb_shm="$run_dir/fb.shm"
hid_pipe="$run_dir/hid.pipe"
mdns_sock="$run_dir/mDNSResponder"
session_env="$run_dir/session.env"
owner_marker="$run_dir/.ashnazg-owner"
seed_device="$R/a5/app-launch/simdevice/s2-mig1"
SETTLE="${SETTLE:-5}"   # between the two launchctl list health checks
REQ_TIMEOUT=25     # per simspawn health call
BOOT_WAIT=900      # SpringBoard + backboardd + first frame
APP_TIMEOUT="${APP_TIMEOUT:-300}"   # a5-launch-fast install + launch, seconds (as in sim-ctl.sh)

usage() {
    cat <<EOF
Usage: p2/run-sim.sh [options]

Boot one Darling iOS simulator session with the live display viewer, optionally install and
launch an app, and keep it running until Ctrl+C. Only one session may run at a time
(flock on a5/darling-run.lock).

Options:
  -h, --help        Show this help and exit; touches no lock, file or Darling process.
      --port <N>    Viewer HTTP port (default 8765).
      --host <addr> Viewer bind address (default 127.0.0.1).
      --label <name> Session label, [a-zA-Z0-9_-]+ (default live). Gives device s2-<label>
                    and log dir $OUT_ROOT/session-<label>.
      --app <path>  App bundle to install and launch
                    (default $R/p2/build/x86_64/P2TouchProbe-no-dl.app).
      --no-app      Boot to SpringBoard only; install/launch nothing.
      --inspector [port]
                    Inject p3/inspector/SimInspector.dylib into every guest process
                    (SIM_INSPECTOR_PORT, default 8790, or --inspector-port <N>) and
                    record INSPECTOR_PORT in session.env. With --app it is pinned to
                    that bundle id; without --app it attaches to any non-Apple app.
      --inspector-port <N>
                    Inspector port (implies --inspector).
      --metal-guard Inject p3/metal-guard/SimMetalGuard.dylib and set SIM_METAL_GUARD=1,
                    so the app survives a host without Metal.

Ctrl+C (or SIGTERM) stops the viewer, runs 'darling shutdown', removes
p2/run/{fb.shm,hid.pipe,session.env}, the s2-<label> device clone and the NVMe prefix. Logs stay in
$OUT_ROOT/session-<label>.

Environment:
  APP_TIMEOUT       Seconds allowed for the app install + launch (positive integer, default 300).
EOF
}

die() { printf 'run-sim: %s\n' "$*" >&2; exit 1; }

port=8765
host=127.0.0.1
label=live
app="$R/p2/build/x86_64/P2TouchProbe-no-dl.app"
app_mode=1
inspector=0
inspector_port=8790
metal_guard=0
while [ "$#" -gt 0 ]; do
    if [[ "$1" == --*=* ]]; then set -- "${1%%=*}" "${1#*=}" "${@:2}"; fi
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --port|--host|--label|--app|--inspector-port)
            [ "$#" -ge 2 ] || die "$1 needs a value (see --help)"
            case "$1" in
                --port) port="$2" ;;
                --host) host="$2" ;;
                --label) label="$2" ;;
                --app) app="$2" ;;
                --inspector-port) inspector=1; inspector_port="$2" ;;
            esac
            shift 2 ;;
        --inspector)
            inspector=1
            if [ "$#" -ge 2 ] && [[ "$2" != -* ]]; then
                [[ "$2" =~ ^[0-9]+$ ]] || die "invalid inspector port '$2'"
                inspector_port="$2"; shift 2
            else shift; fi ;;
        --metal-guard) metal_guard=1; shift ;;
        --no-app) app_mode=0; shift ;;
        *) usage >&2; die "unknown option: $1" ;;
    esac
done

[[ "$label" =~ ^[a-zA-Z0-9_-]+$ ]] || die "invalid label '$label' (allowed: a-zA-Z0-9_-)"
[[ "$port" =~ ^[0-9]+$ ]] || die "invalid port '$port'"
[ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "port out of range: $port"
[[ "$inspector_port" =~ ^[0-9]+$ ]] || die "invalid inspector port '$inspector_port'"
[ "$inspector_port" -ge 1 ] && [ "$inspector_port" -le 65535 ] || die "inspector port out of range: $inspector_port"
[ -n "$host" ] || die "empty --host"
[[ "$APP_TIMEOUT" =~ ^[1-9][0-9]*$ ]] || die "invalid APP_TIMEOUT '$APP_TIMEOUT' (positive integer seconds)"

out="$OUT_ROOT/session-$label"
device="s2-$label"
dev="$R/a5/app-launch/simdevice/$device"
prefix=""
viewer_pid=""
mdns_pid=""
exec_pid=""
send_pid=""
app_timeout_pid=""   # the backgrounded app install timeout while it runs (see install_app_bundle)
app_rc=""
dev_cloned=no
run_files_created=no
owner_published=no
session_env_tmp=""
bundle_id=""

check_run_slots() {
    local slot
    for slot in "$dev" "$session_env" "$fb_shm" "$hid_pipe" "$mdns_sock" "$owner_marker"; do
        if [ -e "$slot" ] || [ -L "$slot" ]; then
            die "session path already exists: $slot"
        fi
    done
}

# Called with the run lock held. stdin is the unified cgroup membership listing.
prepare_run_slots() {
    local line service="" marker_tmp
    while IFS= read -r line; do
        [[ "$line" == 0::/* ]] || continue
        line=${line##*/}
        if [[ "$line" =~ ^ashnazg-linux-sim-[0-9a-f]{32}\.service$ ]]; then
            service=$line
        fi
        break
    done
    if [ -n "$service" ] && [ "$label" = mig1 ]; then
        die "managed sessions cannot use the seed label: $label"
    fi
    check_run_slots
    [ -n "$service" ] || return 0
    mkdir -p "$run_dir" || die "cannot create $run_dir"
    # Stage beside run/ so an interrupted publication cannot leave debris in it.
    marker_tmp=$(mktemp "$run_dir.owner.XXXXXX") || die "cannot stage owner marker"
    if ! printf '%s\n%s\n' "$service" "$label" > "$marker_tmp" ||
        ! ln -T -- "$marker_tmp" "$owner_marker"; then
        rm -f -- "$marker_tmp"
        die "cannot publish owner marker: $owner_marker"
    fi
    rm -f -- "$marker_tmp"
    owner_published=yes
}

finish_run_slots() {
    local slot
    if [ "$owner_published" = yes ]; then
        for slot in "$dev" "$session_env" "$session_env_tmp" "$fb_shm" "$hid_pipe" "$mdns_sock"; do
            if [ -e "$slot" ] || [ -L "$slot" ]; then
                return
            fi
        done
        if [ -n "$prefix" ] && { [ -e "$prefix" ] || [ -L "$prefix" ] ||
            [ -e "$prefix.workdir" ] || [ -L "$prefix.workdir" ]; }; then
            return
        fi
        rm -f -- "$owner_marker"
    fi
    if [ "$run_files_created" = yes ] || [ "$owner_published" = yes ]; then
        rmdir "$run_dir" 2>/dev/null || true
    fi
}

publish_session_env() {
    session_env_tmp=$(mktemp -- "$session_env.XXXXXX") || return 1
    if {
        printf 'LABEL=%q\n' "$label" &&
        printf 'PREFIX=%q\n' "$prefix" &&
        printf 'DEVICE=%q\n' "$device" &&
        printf 'SVC=%q\n' "$svc" &&
        printf 'OUT=%q\n' "$out" &&
        printf 'HOST=%q\n' "$host" &&
        printf 'PORT=%q\n' "$port" &&
        printf 'MDNS_LOG=%q\n' "$out/mdns-shim.log" &&
        printf 'FB_SHM=%q\n' "$fb_shm" &&
        printf 'HID_PIPE=%q\n' "$hid_pipe" &&
        printf 'SESSION_ROOT=%q\n' "$W" &&
        { [ -z "$inspector_env" ] || printf 'INSPECTOR_PORT=%q\n' "$inspector_env"; }
    } > "$session_env_tmp" && mv -T -- "$session_env_tmp" "$session_env"; then
        session_env_tmp=""
        return 0
    fi
    return 1
}

signal_session() {  # $1 = signal name; only this session's processes (prefix / device match)
    local sig="$1" p c
    [ "$dev_cloned" = yes ] || return 0
    for p in /proc/[0-9]*; do
        [ -r "$p/cmdline" ] || continue
        c=$(tr '\0' ' ' 2>/dev/null < "$p/cmdline") || continue
        case "$c" in
            "darlingserver $prefix "*) kill "-$sig" "${p#/proc/}" 2>/dev/null ;;
            "launchd_sim /Volumes/"*"$device"*) kill "-$sig" "${p#/proc/}" 2>/dev/null ;;
        esac
    done
}

stop_app_install() {  # terminate and reap the active app install timeout; no-op when none
    local pid="$app_timeout_pid"
    [ -n "$pid" ] || return 0
    app_timeout_pid=""
    printf 'stopping app install (timeout pid=%s)\n' "$pid"
    kill -TERM "$pid" 2>/dev/null
    # timeout forwards TERM to a5-launch-fast and sends KILL 3s later (--kill-after=3s), so
    # this wait is bounded; it also reaps the child.
    wait "$pid" 2>/dev/null
}

install_app_bundle() {  # install + launch the app; sets app_rc, launch_line and app_line
    mkdir -p "$dev/data/tmp"
    rm -f "$dev/data/tmp/p2-probe.txt"
    echo "installing and launching $bundle_id from $app..."
    # Backgrounded and waited on, not a foreground child: bash runs a trap only after a
    # foreground child exits, which left INT deferred until the app finished. wait returns as
    # soon as a trapped signal arrives, and the EXIT trap (cleanup) then stops this child.
    timeout --foreground --kill-after=3s "${APP_TIMEOUT}s" "${base[@]}" "$launcher" exec "$asuser" \
        "/Volumes/SystemRoot$simspawn_bin" "$svc" "${envargs[@]}" -- \
        "$lc" asuser 501 "/Volumes/SystemRoot$tool_host" "/Volumes/SystemRoot$app" "$bundle_id" \
        "/Volumes/SystemRoot$dev/data/tmp/p2-probe.txt" 1 "$guest_rt" "/Volumes/SystemRoot$dev/data" \
        </dev/null > "$out/tool.stdout" 2> "$out/tool.stderr" 9>&- &
    app_timeout_pid=$!
    wait "$app_timeout_pid"
    app_rc=$?
    app_timeout_pid=""
    launch_line="exit=$app_rc"
    app_line="$bundle_id  ($app)"
    grep -a -E 'install ok|A5_LAUNCH' "$out/tool.stdout" | tail -3 | sed 's/^/  /'
    [ "$app_rc" -eq 0 ] || printf 'warning: app launch exited %s; see %s/tool.stdout\n' "$app_rc" "$out"
}

cleanup() {
    local rc=$?
    trap - EXIT
    # Stop signals from here on (Ctrl+C, a repeated SIGTERM from the supervisor) are ignored.
    # Resetting TERM to default here let a second SIGTERM kill this shell halfway through.
    trap '' INT TERM HUP
    stop_app_install
    if [ "$dev_cloned" != yes ]; then
        finish_run_slots
        exit "$rc"
    fi
    printf '\nshutting down (label=%s)...\n' "$label"
    if [ -n "$viewer_pid" ] && kill -0 "$viewer_pid" 2>/dev/null; then
        kill -TERM "$viewer_pid" 2>/dev/null
        wait "$viewer_pid" 2>/dev/null
    fi
    if [ -n "$mdns_pid" ] && kill -0 "$mdns_pid" 2>/dev/null; then
        kill -TERM "$mdns_pid" 2>/dev/null
        wait "$mdns_pid" 2>/dev/null
    fi
    [ -z "$exec_pid" ] || kill -TERM "$exec_pid" 2>/dev/null
    [ -z "$send_pid" ] || kill -TERM "$send_pid" 2>/dev/null
    if [ -n "$prefix" ] && [ -d "$prefix" ] && [ -n "${base+x}" ]; then
        timeout --foreground --kill-after=3s 20s "${base[@]}" "$launcher" shutdown </dev/null > "$out/shutdown.log" 2>&1
        printf 'darling shutdown exit=%s\n' "$?"
    fi
    # systemd handles any remaining processes in a managed session's cgroup.
    if [ "$owner_published" != yes ]; then
        signal_session TERM
        sleep 2
        signal_session KILL
    fi
    [ -z "$session_env_tmp" ] || rm -f -- "$session_env_tmp"
    if [ "$run_files_created" = yes ]; then
        rm -f "$fb_shm" "$hid_pipe" "$mdns_sock" "$session_env"
    fi
    if [ -n "$prefix" ]; then
        rm -rf "$prefix" "$prefix.workdir" 2>/dev/null
        if [ -e "$prefix" ] || [ -e "$prefix.workdir" ]; then
            find "$prefix" "$prefix.workdir" -type d ! -perm -u+x -exec chmod u+rwx {} + 2>/dev/null
            chmod -R u+rwx "$prefix" "$prefix.workdir" 2>/dev/null
            rm -rf "$prefix" "$prefix.workdir" 2>/dev/null
        fi
        [ -e "$prefix" ] && printf 'prefix not removed: %s\n' "$prefix"
    fi
    if [ "$dev_cloned" = yes ]; then
        rm -rf "$dev" 2>/dev/null
        [ -e "$dev" ] && printf 'device clone not removed: %s\n' "$dev"
    fi
    finish_run_slots
    printf 'cleaned up; logs kept in %s\n' "$out"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Sourced rather than executed: stop here, with the functions and traps above defined. The stop
# path test (p2/test-run-sim-stop.sh) sources this file and drives the real cleanup and install.
if [ "${BASH_SOURCE[0]}" != "$0" ]; then return 0; fi

# ---- preflight (no Darling contact before this point) ----
[ -x "$launcher" ] || die "darling launcher not found: $launcher"
[ -x "$asuser" ] || die "missing helper: $asuser"
[ -x "$simspawn_bin" ] || die "missing helper: $simspawn_bin"
[ -x "$notify_probe" ] || die "missing helper: $notify_probe"
[ -x "$boot_control" ] || die "missing helper: $boot_control"
[ -d "$host_rt" ] || die "missing runtime root: $host_rt"
[ -d "$seed_device" ] || die "missing seed device: $seed_device"
[ -x "$LD/viewer.py" ] || die "missing viewer: $LD/viewer.py"

if [ "$app_mode" = 1 ]; then
    [ -d "$app" ] || die "app bundle not found: $app (or use --no-app)"
    [ -x "$tool_host" ] || die "missing launcher: $tool_host"
    bundle_id=$(python3 -I - "$app" <<'PYBUNDLE'
import plistlib, sys
with open(sys.argv[1] + "/Info.plist", "rb") as f:
    print(plistlib.load(f).get("CFBundleIdentifier", ""))
PYBUNDLE
    ) || true
    [ -n "$bundle_id" ] || die "cannot read CFBundleIdentifier from $app/Info.plist"
fi

# ---- optional guest injection (unset = no DYLD_INSERT_LIBRARIES at all) ----
dyld_parts=()
inspector_env=""
inspector_app=""
metal_env=""
if [ "$inspector" = 1 ]; then
    dylib="$R/p3/inspector/SimInspector.dylib"
    [ -f "$dylib" ] || die "missing $dylib (run p3/inspector/build-macos.sh)"
    dyld_parts+=("/Volumes/SystemRoot$dylib")
    inspector_env="$inspector_port"
    [ -z "$bundle_id" ] || inspector_app="$bundle_id"
fi
if [ "$metal_guard" = 1 ]; then
    dylib="$R/p3/metal-guard/SimMetalGuard.dylib"
    [ -f "$dylib" ] || die "missing $dylib (run p3/metal-guard/build-macos.sh)"
    dyld_parts+=("/Volumes/SystemRoot$dylib")
    metal_env=1
fi
dyld_env=""
[ "${#dyld_parts[@]}" -eq 0 ] || dyld_env=$(IFS=:; echo "${dyld_parts[*]}")
[ -z "$dyld_env" ] || echo "injecting: $dyld_env"

[ -w "$R/a5" ] || die "cannot write under $R/a5"
check_run_slots
if command -v ss >/dev/null && ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; then
    die "port $port is already in use"
fi
n=$(pgrep -c -x darlingserver 2>/dev/null); n=${n:-0}
[ "$n" -eq 0 ] || die "$n darlingserver process(es) already running; another session is up"
mem_gb=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
[ "$mem_gb" -ge 8 ] || die "only ${mem_gb}G RAM available; need >= 8G"
free_gb=$(df -BG --output=avail "$R" | tail -1 | tr -dc '0-9')
[ "${free_gb:-0}" -ge 20 ] || die "only ${free_gb}G free on $R; need >= 20G"

# ---- one Darling session at a time ----
exec 9>"$lock" || die "cannot open run lock: $lock"
flock -n 9 || die "another Darling session holds $lock; wait for it to finish"
prepare_run_slots < /proc/self/cgroup || die "cannot prepare session paths"
ulimit -c 0 || die "cannot disable core dumps"
mkdir -p "$out" "$out/dumps" "$W/tmp"
command -v zstd >/dev/null || printf 'note: zstd missing, skipping compressed logs\n'
printf 'label=%s host=%s port=%s app=%s\n' "$label" "$host" "$port" "$([ "$app_mode" = 1 ] && echo "$app" || echo none)" > "$out/session.txt"
printf 'lock acquired at %s\n' "$(date -Is)" >> "$out/session.txt"

# ---- temporary device clone (deleted on exit) ----
echo "cloning $seed_device -> $dev (one-off)..."
cp -a "$seed_device" "$dev" || die "cannot clone $seed_device -> $dev"
dev_cloned=yes
# SFB_DUMP_MAX=0: no timed frame dumps (each raw dump is ~12 MB); create $out/dumps/trigger
# from the guest side to take one on demand.
SFB_DUMP_INTERVAL=2 SFB_DUMP_MAX=0 python3 -I "$R/a8/tools/gen-session-rn1.py" "$device" > "$out/gen-session.txt" || die "gen-session failed"
mkdir -p "$run_dir" "$out/dumps"
rm -f "$out/sfb-null-calls.txt"
: > "$hid_pipe"
run_files_created=yes
python3 -I - "$dev/data/var/run/launchd_bootstrap.plist" "$fb_shm" "$hid_pipe" "$out/simhid.log" "$out/sfb-null-calls.txt" "$out/dumps" "$mdns_sock" "$LD" "$dyld_env" "$inspector_env" "$inspector_app" "$metal_env" <<'PYPLIST' > "$out/plist-patch.txt" || die "cannot patch launchd_bootstrap.plist"
import plistlib, sys
plist_path, shm, pipe, simhid_log, sfb_null_log, dump_dir, mdns, ld, dyld, inspector, inspector_app, metal = sys.argv[1:]
values = {
    'SIMULATOR_FRAMEBUFFER_FRAMEWORK': '/Volumes/SystemRoot' + ld + '/SimFramebuffer.framework/SimFramebuffer',
    'SFB_LIVE_SHM': '/Volumes/SystemRoot' + shm,
    'SFB_NULL_LOG': '/Volumes/SystemRoot' + sfb_null_log,
    'SFB_DUMP_DIR': '/Volumes/SystemRoot' + dump_dir,
    'SIMULATOR_HID_SYSTEM_MANAGER': '/Volumes/SystemRoot' + ld + '/SimulatorHID.framework',
    'SFB_HID_PIPE': '/Volumes/SystemRoot' + pipe,
    'SIMHID_LOG': '/Volumes/SystemRoot' + simhid_log,
    'DNSSD_UDS_PATH': '/Volumes/SystemRoot' + mdns,
}
# Only the flags that were asked for: without them the guest env is unchanged.
for key, value in (('DYLD_INSERT_LIBRARIES', dyld), ('SIM_INSPECTOR_PORT', inspector),
                   ('SIM_INSPECTOR_APP', inspector_app), ('SIM_METAL_GUARD', metal)):
    if value: values[key] = value
with open(plist_path, 'rb') as f: data = plistlib.load(f)
def patch(obj):
    if isinstance(obj, dict):
        for key, value in list(obj.items()):
            if key in values: obj[key] = values[key]
            else: patch(value)
    elif isinstance(obj, list):
        for value in obj: patch(value)
patch(data)
child = data['Bootstrap']['Child']
child.update(values)
with open(plist_path, 'wb') as f: plistlib.dump(data, f, fmt=plistlib.FMT_XML, sort_keys=True)
for key in values: print(f'{key}={child[key]}')
PYPLIST

svc="com.apple.CoreSimulator.SimDevice.$(python3 -I -c "import uuid,sys; print(str(uuid.uuid5(uuid.NAMESPACE_URL, 'launchd-sim:'+sys.argv[1])).upper())" "$device")"
mapfile -t simenv < <(python3 -I "$R/a8/tools/sim-env-sv5.py" "$device")
for i in "${!simenv[@]}"; do
    case "${simenv[$i]}" in
        SFB_DUMP_DIR=*) simenv[i]="SFB_DUMP_DIR=/Volumes/SystemRoot$out/dumps" ;;
        SFB_NULL_LOG=*) simenv[i]="SFB_NULL_LOG=/Volumes/SystemRoot$out/sfb-null-calls.txt" ;;
    esac
done
envargs=(); for e in "${simenv[@]}"; do envargs+=(--env "$e"); done
prefix="$(mktemp -d "$out/prefix.XXXX")" || die "cannot create NVMe prefix"
base=(env -i PATH=/usr/bin:/bin HOME="$HOME" DPREFIX="$prefix" DARLING_ROOTLESS=1 TMPDIR="$W/tmp" DSERVER_LOG_LEVEL=error DSERVER_LOG_CATEGORIES=process)

# ---- viewer first: the URL is live as soon as the browser is opened ----
python3 -u "$LD/viewer.py" --shm "$fb_shm" --hid-pipe "$hid_pipe" --host "$host" --port "$port" > "$out/viewer.log" 2>&1 9>&- &
viewer_pid=$!
for _ in $(seq 1 60); do
    grep -aq 'SimFramebuffer viewer:' "$out/viewer.log" && break
    kill -0 "$viewer_pid" 2>/dev/null || { cat "$out/viewer.log" >&2; die "viewer failed to start (port $port in use?)"; }
    sleep 0.1
done
grep -aq 'SimFramebuffer viewer:' "$out/viewer.log" || die "viewer did not become ready; see $out/viewer.log"
printf 'viewer pid=%s at %s\n' "$viewer_pid" "$(date -Is)" | tee "$out/viewer.start"
echo "viewer: http://$host:$port/  (blank frames until boot finishes)"

# ---- DNS-SD shim: answers mDNSResponder queries from the Linux host resolver ----
python3 -u "$R/p3/net/mdns_shim.py" --socket "$mdns_sock" --verbose > "$out/mdns-shim.log" 2>&1 9>&- &
mdns_pid=$!
for _ in $(seq 1 30); do
    [ -S "$mdns_sock" ] && break
    kill -0 "$mdns_pid" 2>/dev/null || { cat "$out/mdns-shim.log" >&2; die "mdns_shim failed to start"; }
    sleep 0.1
done
[ -S "$mdns_sock" ] || die "mdns_shim socket did not appear: $mdns_sock"
printf 'mdns_shim pid=%s socket=%s\n' "$mdns_pid" "$mdns_sock" | tee "$out/mdns.start"

# ---- boot: darlingserver control, launchd_sim trampoline ----
echo "booting Darling; this takes a few minutes (progress goes to $out)..."
printf 'prefix=%s\ndevice=%s\nservice=%s\n' "$prefix" "$device" "$svc" | tee "$out/boot.txt"
timeout --foreground --kill-after=3s 60s "${base[@]}" "$launcher" exec "$boot_control" </dev/null > "$out/ds-stdout.txt" 2> "$out/ds-stderr.txt" 9>&- \
    || die "darlingserver control failed; see $out/ds-stderr.txt"
grep -aqFx 'hello from x86_64 Mach-O' "$out/ds-stdout.txt" || die "darlingserver control output missing"
echo "darlingserver control ok"

# $prefix now exists: point both guest paths libsystem_dnssd probes at the host shim socket.
if ! mkdir -p "$prefix/var/run" "$prefix/private/var/run" ||
    ! ln -sf "/Volumes/SystemRoot$mdns_sock" "$prefix/var/run/mDNSResponder" ||
    ! ln -sf "/Volumes/SystemRoot$mdns_sock" "$prefix/private/var/run/mDNSResponder"; then
    die "cannot link mDNSResponder socket into $prefix"
fi

# SCDynamicStoreCopyProxiesWithOptions reads its "Proxies" value from this managed plist first
# (SystemConfiguration _SCDynamicStoreCopyProxiesWithOptions 0x2db84) and only falls back to
# _SCDynamicStoreCopyValue -> configd_sim, which Darling does not run, when the key is missing.
sc_prefs="$prefix/Library/Managed Preferences/mobile"
mkdir -p "$sc_prefs" || die "cannot create $sc_prefs"
cat > "$sc_prefs/com.apple.SystemConfiguration.plist" <<'PLIST' || die "cannot write SystemConfiguration managed preferences"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Proxies</key>
	<dict>
		<key>ExceptionsList</key>
		<array/>
		<key>HTTPEnable</key>
		<integer>0</integer>
		<key>HTTPSEnable</key>
		<integer>0</integer>
	</dict>
</dict>
</plist>
PLIST

tramp="$host_rt/sbin/launchd_sim_trampoline"
lsim="$guest_rt/sbin/launchd_sim"
plist="/Volumes/SystemRoot$dev/data/var/run/launchd_bootstrap.plist"
"${base[@]}" "$launcher" exec "$asuser" "/Volumes/SystemRoot$tramp" "$lsim" "$plist" </dev/null > "$out/trampoline.stdout" 2> "$out/trampoline.stderr" 9>&- &
exec_pid=$!
ls_pid=""
for _ in $(seq 1 150); do
    for p in /proc/[0-9]*; do
        [ -r "$p/cmdline" ] || continue
        c=$(tr '\0' ' ' 2>/dev/null < "$p/cmdline")
        case "$c" in "launchd_sim /Volumes/"*"$device"*) ls_pid="${p#/proc/}";; esac
    done
    [ -n "$ls_pid" ] && break
    kill -0 "$exec_pid" 2>/dev/null || break
    sleep 0.2
done
[ -n "$ls_pid" ] || die "launchd_sim did not start; see $out/trampoline.stderr"
printf 'launchd_sim pid=%s\n' "$ls_pid" | tee "$out/live.txt"

simspawn() {  # $1 = timeout seconds, rest = guest program
    local t="$1"; shift
    timeout --foreground --kill-after=3s "${t}s" "${base[@]}" "$launcher" exec "$asuser" "/Volumes/SystemRoot$simspawn_bin" "$svc" "${envargs[@]}" -- "$@" 9>&-
}

# ck14 bootstrap message: without it launchd_sim answers no launchctl request at all
# (every simspawn times out). 9>&- keeps the flock fd out of the child.
send_bin="/Volumes/SystemRoot$R/a5/sim-stall-2/probe/ck13-send700.iossim.x86_64"
timeout --kill-after=3s 86500s "${base[@]}" "$launcher" exec "$W/build/asuser501" "/Volumes/SystemRoot$simspawn_bin" "$svc" "${envargs[@]}" -- "$send_bin" ck14 "${CK14_HOLD:-86400}" "${CK13_MSGID:-700}" </dev/null > "$out/ck14-host.stdout" 2> "$out/ck14-host.stderr" 9>&- &
send_pid=$!
sleep 6

echo "checking launchd_sim health (launchctl list x2, notify round trip)..."
lc="$guest_rt/bin/launchctl"
simspawn "$REQ_TIMEOUT" "$lc" list </dev/null > "$out/launchctl-list1.txt" 2> "$out/launchctl-list1.err"; lc1_rc=$?
lc1_lines=$(wc -l < "$out/launchctl-list1.txt")
if [ "$lc1_rc" -eq 124 ]; then  # known rp-ns6 logd->notifyd stall: one retry
    echo "launchctl list #1 timed out (exit 124); retrying once in 5s..."
    sleep 5
    simspawn "$REQ_TIMEOUT" "$lc" list </dev/null > "$out/launchctl-list1-retry.txt" 2> "$out/launchctl-list1-retry.err"; lc1_rc=$?
    lc1_lines=$(wc -l < "$out/launchctl-list1-retry.txt")
    printf 'launchctl list #1 retry: exit=%s lines=%s\n' "$lc1_rc" "$lc1_lines" | tee "$out/health-retry1.txt"
fi
sleep "$SETTLE"
simspawn "$REQ_TIMEOUT" "$lc" list </dev/null > "$out/launchctl-list2.txt" 2> "$out/launchctl-list2.err"; lc2_rc=$?
lc2_lines=$(wc -l < "$out/launchctl-list2.txt")
if [ "$lc2_rc" -eq 124 ]; then  # same stall can hit the second probe
    echo "launchctl list #2 timed out (exit 124); retrying once in 5s..."
    sleep 5
    simspawn "$REQ_TIMEOUT" "$lc" list </dev/null > "$out/launchctl-list2-retry.txt" 2> "$out/launchctl-list2-retry.err"; lc2_rc=$?
    lc2_lines=$(wc -l < "$out/launchctl-list2-retry.txt")
    printf 'launchctl list #2 retry: exit=%s lines=%s\n' "$lc2_rc" "$lc2_lines" | tee "$out/health-retry2.txt"
fi
simspawn 60 "/Volumes/SystemRoot$notify_probe" </dev/null > "$out/notify-probe.txt" 2>&1
notify_ok=no
grep -aq 'roundtrip notify_check status=0 changed=1' "$out/notify-probe.txt" && notify_ok=yes
printf 'launchctl list exit=%s lines=%s | list #2 exit=%s lines=%s | notify_roundtrip=%s\n' \
    "$lc1_rc" "$lc1_lines" "$lc2_rc" "$lc2_lines" "$notify_ok" | tee "$out/health.txt"
[ "$lc1_rc" -eq 0 ] && [ "$lc2_rc" -eq 0 ] && [ "$lc1_lines" -gt 0 ] && [ "$lc2_lines" -gt 0 ] && [ "$notify_ok" = yes ] \
    || die "launchd_sim is not healthy; see $out/health.txt and $out/launchctl-list*.txt"
[ "$lc1_lines" -eq 9 ] || printf 'note: launchctl list returned %s lines (proven boot expects 9)\n' "$lc1_lines"

host_pid_for() {
    local needle="$1" p c
    for p in /proc/[0-9]*; do
        [ -r "$p/cmdline" ] || continue
        c=$(tr '\0' ' ' 2>/dev/null < "$p/cmdline") || continue
        case "$c" in *"$needle"*) printf '%s\n' "${p#/proc/}"; return 0;; esac
    done
    return 1
}
frame_seq() {
    python3 -I - "$fb_shm" 2>/dev/null <<'PYSEQ' || printf '0\n'
import struct, sys
try: raw = open(sys.argv[1], "rb").read(64)
except OSError: raw = b""
print(struct.unpack("<QIIIIIIQQ16s", raw)[7] if len(raw) == 64 and raw[:8] == b"SFBLIVE2" else 0)
PYSEQ
}

echo "waiting for SpringBoard, backboardd and the first frame (up to ${BOOT_WAIT}s)..."
t0=$(date +%s); last_note=0; sb=""; bb=""; seq=0
while :; do
    kill -0 "$ls_pid" 2>/dev/null || die "launchd_sim (pid $ls_pid) exited during boot; see $out/"
    sb=$(host_pid_for "/SpringBoard") || sb=""
    bb=$(host_pid_for "/backboardd") || bb=""
    seq=$(frame_seq)
    [ -n "$sb" ] && [ -n "$bb" ] && [ "$seq" -gt 0 ] && break
    el=$(( $(date +%s) - t0 ))
    [ "$el" -ge "$BOOT_WAIT" ] && die "not ready after ${BOOT_WAIT}s (springboard=${sb:-no} backboardd=${bb:-no} frame_seq=$seq); see $out/"
    if [ $(( el - last_note )) -ge 15 ]; then
        printf '  %ss springboard=%s backboardd=%s frame_seq=%s\n' "$el" "${sb:-no}" "${bb:-no}" "$seq"
        last_note=$el
    fi
    sleep 1
done
printf 'ready: springboard pid=%s backboardd pid=%s frame_seq=%s at %s\n' "$sb" "$bb" "$seq" "$(date -Is)" | tee "$out/ready.txt"

# ---- warm-session descriptor: lets p2/sim-ctl.sh and p3/ui-test --warm reuse this boot ----
publish_session_env || die "cannot write $session_env"
echo "warm session descriptor: $session_env (p2/sim-ctl.sh status)"

# ---- install + launch the app (bundle id read from <app>/Info.plist) ----
app_line="none (SpringBoard only)"
launch_line="not requested"
if [ "$app_mode" = 1 ]; then
    install_app_bundle
    seq=$(frame_seq)
fi

cat <<EOF

  ============================================================
   iOS simulator is up   label=$label
   viewer : http://$host:$port/
   frame  : seq=$seq
   app    : $app_line   ($launch_line)
   logs   : $out
   device : $dev
  ------------------------------------------------------------
   ctl.py:
     python3 $LD/ctl.py --shm $fb_shm --hid-pipe $hid_pipe status
     python3 $LD/ctl.py --shm $fb_shm --hid-pipe $hid_pipe tap 201 437
     python3 $LD/ctl.py --shm $fb_shm --hid-pipe $hid_pipe swipe 201 700 201 200 400
     python3 $LD/ctl.py --shm $fb_shm --hid-pipe $hid_pipe screenshot /tmp/frame.png
   text (viewer type box, or):
     curl -s -X POST http://$host:$port/input/text -H 'Content-Type: application/json' -d '{"text":"hello\\n"}'

   Press Ctrl+C to shut down cleanly.
  ============================================================

EOF

wait "$viewer_pid" 2>/dev/null
echo "viewer exited"
