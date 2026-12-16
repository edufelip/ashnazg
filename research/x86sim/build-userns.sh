#!/usr/bin/env bash
# Build as the runner account. Privileged installation is a separate admin step.
set -euo pipefail
umask 077
root=$(realpath -e -- "${X86SIM_TRIAL_ROOT:?set the private trial root}")
out=${1:?supply a fresh output filename}
[[ $EUID != 0 && -O $root && $(stat -c %a "$root") == 700 && ! -e $out && ! -L $out ]]
build=$(cat "$root/release/squashfs-root/usr/share/x86sim/DARLING_ID")
[[ $build =~ ^[0-9a-f]{16}$ && $root =~ ^/[a-zA-Z0-9_./-]+$ ]] || {
    echo 'Invalid build ID or unsupported trial root' >&2
    exit 1
}
cache=$root/state/cache/x86sim
gcc -static -O2 -Wall -Wextra -Werror -DASHNAZG_UID="$EUID" \
    "-DASHNAZG_CACHE=\"$cache\"" "-DASHNAZG_DARLING_ID=\"$build\"" \
    "$(dirname "$0")/userns.c" -o "$out"
"$out" --matches "$cache" "$build"
