#!/usr/bin/env bash
# Install the CLI and its matching Python adapters together without replacing the global CLI.
set -euo pipefail
umask 077
root=${X86SIM_TRIAL_ROOT:?set the existing private root}
prefix=${1:-$HOME/.local/opt/ashnazg-x86sim}
bin=${2:-target/release/ashnazg}
src=$(cd "$(dirname "$0")" && pwd)
[[ -x $bin && $root == /* && ! -L $root && -O $root && $(stat -c %a "$root") == 700 ]]
[[ ! -e $prefix && ! -L $prefix ]] || { echo "Use a fresh install directory" >&2; exit 2; }
mkdir -p "$(dirname "$prefix")"
temp=$(mktemp -d "$prefix.new.XXXXXXXX")
trap 'rm -rf -- "$temp"' EXIT
home=$temp/share/ashnazg/x86sim
install -Dm700 "$bin" "$temp/bin/ashnazg"
mkdir -p "$home/flows"
install -m700 "$src/engine" "$src/export-ios-js.sh" "$src/export-isolated.sh" "$home/"
install -m600 "$src"/{app_profiles,auth_check,journey,map_check,perf,profile_batch,profile_ci,qualify,session,trial,verify_app}.py "$home/"
install -m600 "$src"/flows/*.json "$home/flows/"
printf '%s\n' "$root" > "$temp/root"
unset ASHNAZG_X86SIM_HOME
"$temp/bin/ashnazg" x86sim trial --help >/dev/null
"$temp/bin/ashnazg" x86sim qualify --help | grep -q -- '--extended-guest'
"$temp/bin/ashnazg" x86sim session --help >/dev/null
(cd "$temp" && sha256sum bin/ashnazg share/ashnazg/x86sim/{engine,*.sh,*.py,flows/*.json} > SHA256SUMS)
mv -Tn "$temp" "$prefix"
[[ ! -e $temp ]]
