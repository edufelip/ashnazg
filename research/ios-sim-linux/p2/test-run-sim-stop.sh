#!/usr/bin/env bash
# p2/test-run-sim-stop.sh - regression test for run-sim.sh stop handling and APP_TIMEOUT.
#
# Sources the real run-sim.sh (it returns right after defining cleanup and install_app_bundle,
# so the real traps are installed) and drives its real install step and cleanup against
# harmless stand-ins: a fake darling that sleeps, exits or ignores TERM. No Darling, no device,
# all run paths and locks live under one mktemp directory.
#
# Cases: normal exit; app timeout (124); a Ctrl+C (whole process group) during the install wait,
# then TERM during cleanup; a supervisor's signal to the script only during the wait, then TERM
# or INT during cleanup (the launch keeps running unless cleanup stops it); a launch that ignores
# TERM (needs the --kill-after escalation); APP_TIMEOUT validation; direct execution. Every
# interrupt case also checks that cleanup finished and that no stand-in process survives.
#
# Usage: p2/test-run-sim-stop.sh        (RUN_SIM_SCRIPT=/path/to/run-sim.sh tests another copy)
set -u
set -m   # job control: each harness gets its own process group and default INT/TERM dispositions
         # (a plain background job in a non-interactive shell would ignore SIGINT on entry)

here=$(cd "$(dirname "$0")" && pwd)
script="${RUN_SIM_SCRIPT:-$here/run-sim.sh}"
T=$(mktemp -d "${TMPDIR:-/tmp}/run-sim-stop.XXXXXX") || exit 1
pass=0; fail=0; HPID=""; RC=""; CASE_DIR=""

alive() {  # pid is running, or unreaped but not exited (a zombie has exited)
    [ -r "/proc/$1/status" ] && ! grep -q '^State:[[:space:]]*Z' "/proc/$1/status" 2>/dev/null
}

cleanup_test() {
    local f p
    [ -n "$HPID" ] && kill -KILL "$HPID" 2>/dev/null
    shopt -s nullglob
    for f in "$T"/*/stub/stub.pids; do   # a failed case must not leave stand-ins behind
        while read -r p; do alive "$p" && kill -KILL "$p" 2>/dev/null; done < <(tr ' ' '\n' < "$f")
    done
    if [ -n "${KEEP_T:-}" ]; then echo "kept $T"; else rm -rf "$T"; fi
}
trap cleanup_test EXIT

check() {  # $1 = description; the rest = a command that must succeed
    local desc=$1; shift
    if "$@" >/dev/null 2>&1; then pass=$((pass + 1)); echo "  ok    $desc"
    else fail=$((fail + 1)); echo "  FAIL  $desc"; fi
}

# ---- stand-ins: a fake darling ("exec" = the app install, "shutdown" = teardown) ----
mkdir -p "$T/launcher/bin"
cat > "$T/launcher/bin/darling" <<'STUB'
#!/usr/bin/env bash
case "$1" in
    exec)
        printf '%s %s\n' "$PPID" "$$" >> "$STUB_DIR/stub.pids"   # install timeout pid, this pid
        : > "$STUB_DIR/exec-started"
        case "${STUB_MODE:-fast}" in
            fast)     echo "install ok"; echo "A5_LAUNCH stub"; exit 0 ;;
            hang)     exec sleep 600 ;;
            stubborn) trap '' TERM; exec sleep 600 ;;   # ignores TERM: only KILL stops it
        esac ;;
    shutdown)
        : > "$STUB_DIR/shutdown-started"
        sleep 2   # the window in which a repeated stop signal arrives
        : > "$STUB_DIR/shutdown-done"
        exit 0 ;;
esac
exit 0
STUB
chmod +x "$T/launcher/bin/darling"

export TEST_UNIT=ashnazg-linux-sim-0123456789abcdef0123456789abcdef.service

# ---- driver: sources the real script, sets up the install-step state, then exits normally ----
cat > "$T/harness.sh" <<'DRIVER'
#!/usr/bin/env bash
set -- --label stoptest --app "$T_APP"
source "$RUN_SIM_SCRIPT"          # real traps, cleanup and install_app_bundle; stops before preflight
# The real prefix shape (env -i ...): it just execs the stand-in, passing on what it needs.
# An empty array would make cleanup skip 'darling shutdown' (${base+x} tests element 0).
base=(env -i PATH=/usr/bin:/bin "STUB_DIR=$STUB_DIR" "STUB_MODE=${STUB_MODE:-fast}")
# Feed the real fallback matcher a synthetic match and intercept its signals.
# Explicit child cleanup still uses the real kill builtin.
tr() {
    : > "$STUB_DIR/fallback-scan"
    printf 'darlingserver %s fixture' "$prefix"
}
kill() {
    if [ "${FUNCNAME[1]:-}" = signal_session ]; then
        printf '%s\n' "$1" >> "$STUB_DIR/fallback-signals"
        return 0
    fi
    builtin kill "$@"
}
sleep() {
    if [ "${FUNCNAME[1]:-}" = cleanup ] && [ "$1" = 2 ]; then
        : > "$STUB_DIR/fallback-sleep"
        return 0
    fi
    command sleep "$@"
}
mkdir -p "$R/a5"
exec 9>"$lock"
flock -n 9 || exit 1
if [ "${TEST_UNMANAGED:-0}" = 1 ]; then
    prepare_run_slots <<< '0::/user.slice/unmanaged.scope'
else
    prepare_run_slots <<< "0::/user.slice/$TEST_UNIT"
    printf '%s\n%s\n' "$TEST_UNIT" "$label" | cmp - "$owner_marker" || exit 1
fi
svc=stub-svc; envargs=(); lc=/stub/lc; bundle_id=com.example.stub
mkdir -p "$dev" "$run_dir" "$out" && : > "$fb_shm" || exit 1
prefix=$(mktemp -d "$out/prefix.XXXX")
run_files_created=yes
dev_cloned=yes
inspector_env=12345
mv() {
    # At the rename boundary, only the staging file should exist and it should be complete.
    [ "$3" = "$session_env_tmp" ] && [ "$4" = "$session_env" ] || return 1
    [[ "$3" == "$session_env".* ]] && [ ! -e "$session_env" ] || return 1
    cmp "$3" <(printf 'LABEL=%q\nPREFIX=%q\nDEVICE=%q\nSVC=%q\nOUT=%q\nHOST=%q\nPORT=%q\nMDNS_LOG=%q\nFB_SHM=%q\nHID_PIPE=%q\nSESSION_ROOT=%q\nINSPECTOR_PORT=%q\n' \
        "$label" "$prefix" "$device" "$svc" "$out" "$host" "$port" "$out/mdns-shim.log" \
        "$fb_shm" "$hid_pipe" "$W" "$inspector_env") || return 1
    if [ "${TEST_FAIL_RENAME:-0}" = 1 ]; then
        : > "$STUB_DIR/rename-rejected"
        return 1
    fi
    command mv "$@" || return 1
    : > "$STUB_DIR/descriptor-renamed"
}
publish_session_env || exit 1
[ -s "$session_env" ] || exit 1
install_app_bundle
echo "harness: $launch_line"
exit 0
DRIVER

# ---- helpers ----
new_case() {  # $1 = name: fresh R, logs and stub state for one case
    CASE_DIR="$T/$1"
    export R="$CASE_DIR/R" M_OUT="$CASE_DIR/logs" STUB_DIR="$CASE_DIR/stub" LAUNCHER_ROOT="$T/launcher"
    export RUN_SIM_SCRIPT="$script" T_APP="$CASE_DIR/Stub.app" W="$CASE_DIR/work"
    mkdir -p "$R" "$M_OUT" "$STUB_DIR" "$T_APP"
}

start_harness() {  # $@ = VAR=value settings; the harness gets its own process group
    local attempt pgrp
    env -u APP_TIMEOUT "$@" bash "$T/harness.sh" > "$CASE_DIR/harness.out" 2>&1 &
    HPID=$!
    # With job control the job leads its own process group, so the harness pid is also the
    # group that a terminal Ctrl+C would signal.
    for (( attempt=0; attempt<50; attempt++ )); do
        pgrp=$(awk '{print $5}' "/proc/$HPID/stat" 2>/dev/null)
        [ "$pgrp" = "$HPID" ] && return 0
        sleep 0.1
    done
    echo "test setup: harness $HPID is not a process group leader" >&2; exit 1
}

wait_for() {  # $1 = file to appear; 20s at most
    local attempt
    for (( attempt=0; attempt<200; attempt++ )); do [ -e "$1" ] && return 0; sleep 0.1; done
    return 1
}

finish_harness() {  # wait for the harness to exit; SIGKILL it after 30s; sets RC
    local attempt
    for (( attempt=0; attempt<300; attempt++ )); do alive "$HPID" || break; sleep 0.1; done
    alive "$HPID" && kill -KILL "$HPID" 2>/dev/null
    wait "$HPID"; RC=$?
}

stubs_gone() {  # no stand-in process from this case is still running
    local p
    [ -s "$STUB_DIR/stub.pids" ] || return 1
    while read -r p; do alive "$p" && return 1; done < <(tr ' ' '\n' < "$STUB_DIR/stub.pids")
    return 0
}

no_leftovers() {  # device clone, NVMe prefix and run files removed
    local out="$M_OUT/session-stoptest"
    [ ! -e "$R/a5/app-launch/simdevice/s2-stoptest" ] || return 1
    ls -d "$out"/prefix.* >/dev/null 2>&1 && return 1
    [ ! -e "$R/p2/run/fb.shm" ] && [ ! -e "$R/p2/run/session.env" ]
}

logged() { grep -qF -- "$1" "$CASE_DIR/harness.out"; }        # $1 must appear in the output
not_logged() { ! grep -qF -- "$1" "$CASE_DIR/harness.out"; }  # $1 must not appear

# An interrupt case. $1 = name; $2 = who gets the first signal during the install wait:
# 'group' = the whole process group, as a terminal Ctrl+C does (timeout forwards INT to the
# launch itself), 'pid' = the harness only, as a supervisor's signal does (the launch keeps
# running unless cleanup stops it); $3 = that first signal; $4 = signal during cleanup, always
# sent to the harness only; $5 = expected exit status. STUB_MODE picks the stand-in behaviour.
interrupt_case() {
    local name=$1 scope=$2 first=$3 second=$4 want=$5 stopped=0
    echo "case: $name (first signal to $scope, STUB_MODE=${STUB_MODE:-hang})"
    new_case "$name"
    start_harness STUB_MODE=${STUB_MODE:-hang}
    if wait_for "$STUB_DIR/exec-started"; then
        if [ "$scope" = group ]; then kill "-$first" -- "-$HPID" 2>/dev/null
        else kill "-$first" "$HPID" 2>/dev/null; fi
        wait_for "$STUB_DIR/shutdown-started" && stopped=1
    fi
    [ "$stopped" -eq 1 ] && kill "-$second" "$HPID" 2>/dev/null   # repeated stop during cleanup
    finish_harness
    check "the install was interrupted and cleanup started" [ "$stopped" -eq 1 ]
    check "harness exit status is $want (got $RC)" [ "$RC" -eq "$want" ]
    check "cleanup ran to the end despite the repeated $second" [ -e "$STUB_DIR/shutdown-done" ]
    check "cleanup stopped the active install timeout" logged "stopping app install"
    check "cleanup printed its final line" logged "cleaned up"
    check "no device clone, NVMe prefix or run files left behind" no_leftovers
    check "no stand-in process survived (orphan check)" stubs_gone
    check "interrupted cleanup releases the marker and run directory" [ ! -e "$R/p2/run" ]
}

echo "stop handling"

echo "case: normal exit"
new_case normal
start_harness STUB_MODE=fast
finish_harness
check "exit status 0 (got $RC)" [ "$RC" -eq 0 ]
check "install output is in the banner evidence" logged "install ok"
check "launch evidence says exit=0" logged "harness: exit=0"
check "no stop path ran for a finished install" not_logged "stopping app install"
check "cleanup printed its final line" logged "cleaned up"
check "no device clone, NVMe prefix or run files left behind" no_leftovers
check "no stand-in process survived (orphan check)" stubs_gone

check "normal cleanup removes the marker and run directory" [ ! -e "$R/p2/run" ]

check "session.env first appears at rename with the complete descriptor" [ -e "$STUB_DIR/descriptor-renamed" ]
check "managed cleanup skips the fallback scan" [ ! -e "$STUB_DIR/fallback-scan" ]
check "managed cleanup skips the fallback signals" [ ! -e "$STUB_DIR/fallback-signals" ]
check "managed cleanup skips the fallback delay" [ ! -e "$STUB_DIR/fallback-sleep" ]

echo "case: descriptor rename fails"
new_case rename-failure
start_harness TEST_FAIL_RENAME=1
finish_harness
check "the complete staged descriptor reached the failing rename" [ -e "$STUB_DIR/rename-rejected" ]
check "descriptor publication failure exits with status 1 (got $RC)" [ "$RC" -eq 1 ]
check "failed publication leaves no staged descriptor or marker" [ ! -e "$R/p2/run" ]

echo "case: unmanaged fallback"
new_case unmanaged
start_harness TEST_UNMANAGED=1
finish_harness
check "unmanaged harness exits successfully (got $RC)" [ "$RC" -eq 0 ]
check "unmanaged cleanup runs the TERM match" grep -qxF -- -TERM "$STUB_DIR/fallback-signals"
check "unmanaged cleanup runs the fallback delay" [ -e "$STUB_DIR/fallback-sleep" ]
check "unmanaged cleanup runs the KILL match" grep -qxF -- -KILL "$STUB_DIR/fallback-signals"
check "unmanaged cleanup removes the run directory" [ ! -e "$R/p2/run" ]

echo "case: app timeout (124)"
new_case timeout124
start_harness STUB_MODE=hang APP_TIMEOUT=1
finish_harness
check "the script goes on after a failed launch (exit 0, got $RC)" [ "$RC" -eq 0 ]
check "launch evidence keeps exit=124" logged "harness: exit=124"
check "warning line is kept" logged "warning: app launch exited 124"
check "no stop path ran for a timed-out install" not_logged "stopping app install"
check "no device clone, NVMe prefix or run files left behind" no_leftovers
check "no stand-in process survived (orphan check)" stubs_gone

STUB_MODE=hang interrupt_case ctrl-c-then-term group INT TERM 130
STUB_MODE=hang interrupt_case supervisor-int-then-term pid INT TERM 130
STUB_MODE=hang interrupt_case supervisor-term-then-int pid TERM INT 143
STUB_MODE=stubborn interrupt_case stubborn-launch-kill-after pid INT INT 130

echo "owner marker"
new_case owner
cat > "$T/owner.sh" <<'DRIVER'
#!/usr/bin/env bash
membership=$1 slot=${2:-} test_label=${3:-stoptest}
set -- --label "$test_label"
source "$RUN_SIM_SCRIPT"
mkdir -p "$R/a5"
exec 9>"$lock"
flock -n 9 || exit 1
if [ -n "$slot" ]; then
    mkdir -p "$run_dir" "${dev%/*}"
    ln -s "$R/missing" "${!slot}"
fi
prepare_run_slots <<< "$membership"
DRIVER
for slot in dev session_env fb_shm hid_pipe mdns_sock owner_marker; do
    new_case "occupied-$slot"
    bash "$T/owner.sh" "0::/user.slice/$TEST_UNIT" "$slot" > "$CASE_DIR/harness.out" 2>&1
    check "managed startup rejects a broken symlink at $slot" logged "session path already exists"
done

new_case unmanaged-owner
mkdir -p "$R/p2/run"
printf 'existing marker\n' > "$R/p2/run/.ashnazg-owner"
bash "$T/owner.sh" '0::/user.slice/unmanaged.scope' > "$CASE_DIR/harness.out" 2>&1
check "unmanaged startup refuses an existing marker" logged "session path already exists"
check "existing marker content is preserved" cmp "$R/p2/run/.ashnazg-owner" <(printf 'existing marker\n')

new_case seed-label
bash "$T/owner.sh" "0::/user.slice/$TEST_UNIT" '' mig1 > "$CASE_DIR/harness.out" 2>&1
check "managed startup rejects the seed label" logged "managed sessions cannot use the seed label"
check "seed rejection publishes no marker" [ ! -e "$R/p2/run" ]

new_case nested-cgroup
check "nested cgroup under the service is unmanaged" bash "$T/owner.sh" "0::/user.slice/$TEST_UNIT/child"
check "unmanaged startup publishes no marker" [ ! -e "$R/p2/run" ]

new_case incomplete
check "cleanup retains the marker while a marked slot remains" bash -s <<'DRIVER'
    source "$RUN_SIM_SCRIPT"
    mkdir -p "$R/a5" || exit 1
    exec 9>"$lock"
    flock -n 9 || exit 1
    prepare_run_slots <<< "0::/user.slice/$TEST_UNIT"
    ln -s "$R/missing" "$session_env" || exit 1
    finish_run_slots
    [ -f "$owner_marker" ] || exit 1
    rm "$session_env" || exit 1
    mkdir -p "$dev" || exit 1
    finish_run_slots
    [ -f "$owner_marker" ]
DRIVER

echo "APP_TIMEOUT"
new_case validate
for v in 0 -5 abc 1.5 10s; do
    for action in install reset; do
        R="$T/empty" APP_TIMEOUT=$v bash "$here/sim-ctl.sh" "$action" Fake.app > "$CASE_DIR/warm.out" 2>&1
        check "warm $action rejects '$v' before session lookup" grep -qF "invalid APP_TIMEOUT '$v'" "$CASE_DIR/warm.out"
    done
    APP_TIMEOUT=$v bash "$script" --label v > "$CASE_DIR/v.out" 2>&1; rc=$?
    if [ "$rc" -eq 1 ] && grep -qF "invalid APP_TIMEOUT '$v'" "$CASE_DIR/v.out" && [ ! -e "$M_OUT/session-v" ]; then
        pass=$((pass + 1)); echo "  ok    APP_TIMEOUT=$v rejected before any session directory exists"
    else
        fail=$((fail + 1)); echo "  FAIL  APP_TIMEOUT=$v rejected (exit 1, got $rc)"
    fi
done
timeout_probe=$(cat <<'DRIVER'
source "$RUN_SIM_SCRIPT"
echo "$APP_TIMEOUT"
DRIVER
)
got=$(APP_TIMEOUT=600 bash -c "$timeout_probe" 2>/dev/null)
check "APP_TIMEOUT=600 is accepted (got '$got')" [ "$got" = 600 ]
got=$(env -u APP_TIMEOUT bash -c "$timeout_probe" 2>/dev/null)
check "APP_TIMEOUT unset gives the 300s default (got '$got')" [ "$got" = 300 ]

echo "direct execution"
new_case direct
help_ok() { bash "$script" --help > "$CASE_DIR/help.out" 2>&1 && grep -qF APP_TIMEOUT "$CASE_DIR/help.out"; }
check "--help still works when run as a script" help_ok
LAUNCHER_ROOT="$T/missing" bash "$script" --label v > "$CASE_DIR/d.out" 2>&1; rc=$?
check "run as a script, it reaches preflight and stops before Darling" \
    bash -c "[ $rc -eq 1 ] && grep -qF 'darling launcher not found' '$CASE_DIR/d.out'"

echo
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
