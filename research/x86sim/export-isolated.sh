#!/usr/bin/env bash
# Run Expo config and Metro inside a new user, PID, mount and network namespace.
set -euo pipefail
umask 077
[[ $# == 5 ]] || { echo 'usage: export-isolated.sh PROFILE REPO BASE HEAD FRESH_DIR' >&2; exit 2; }
profile=$1
repo=$(realpath -e "$2")
base=$3
head=$4
out=$5
[[ $base =~ ^[a-f0-9]{40}$ && $head =~ ^[a-f0-9]{40}$ ]]
case $profile in
  housegains|mychampions|comradia) app=apps/mobile ;;
  easypolitics) app=prototype ;;
  *) exit 2 ;;
esac
# The local dependencies and native base must be refreshed together.
git -C "$repo" diff --quiet "$base" "$head" -- package.json bun.lock yarn.lock \
  "$app"/{package.json,yarn.lock,bun.lock,package-lock.json,ios,plugins,patches,app.json,app.config.*,eas.json} ||
  { echo 'Native inputs changed. Refresh the simulator fixture and dependencies.' >&2; exit 1; }
mkdir -- "$out"
out=$(realpath -e "$out")
mkdir "$out/source" "$out/build"
git -C "$repo" archive "$head" -- "$app" > "$out/source.tar"
tar --extract --file="$out/source.tar" --directory="$out/source" --no-same-owner
rm "$out/source.tar"
if [[ $profile == housegains ]]; then
  git -C "$repo" show "$head:package.json" > "$out/source/package.json"
fi
[[ ! -L $out/source/$app && ! -L $out/source/apps && -d $out/source/$app ]]
deps=()
for dir in "$app/node_modules" node_modules; do
  if [[ -d $repo/$dir ]]; then
    mkdir "$out/source/$dir"
    deps+=(--ro-bind "$repo/$dir" "/repo/$dir")
  fi
done
bwrap --die-with-parent --new-session --unshare-all --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --dev /dev --proc /proc --tmpfs /tmp --dir /home \
  --ro-bind "$(command -v node)" /tools/node --setenv HOME /home --setenv PATH /tools:/usr/bin \
  --ro-bind "$out/source" /repo "${deps[@]}" --bind "$out/build" /build \
  --ro-bind "$(dirname "$0")/export-ios-js.sh" /export.sh \
  /bin/bash /export.sh "$profile" /repo /build/output
