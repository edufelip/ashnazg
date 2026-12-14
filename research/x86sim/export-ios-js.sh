#!/usr/bin/env bash
set -euo pipefail

fail() {
  printf 'export-ios-js: %s\n' "$*" >&2
  exit 1
}

[[ $# == 3 ]] || fail "usage: $0 <profile> <repo-root> <fresh-output-dir>"
case "$1" in
  mychampions|housegains|comradia) app_path=apps/mobile ;;
  easypolitics) app_path=prototype ;;
  *) fail "unsupported profile: $1" ;;
esac

[[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail "requires x86-64 Linux"
[[ -n "$2" && -n "$3" ]] || fail "repository and output paths must be nonempty"
repo=$(realpath -e -- "$2") || fail "repository does not exist"
output=$(realpath -m -- "$3")
[[ ! -e "$3" && ! -L "$3" ]] || fail "destination already exists: $3"
case "$output/" in
  "$repo/"*) fail "destination must be outside the source repository" ;;
esac
cd -- "$repo/$app_path" || fail "app directory is missing: $app_path"

# Start with a clean environment so caller credentials and config overrides cannot
# reach app.config, Babel or Metro. Expo must also ignore project dotenv files.
umask 077
mkdir -- "$output" || fail "could not reserve fresh destination: $output"
complete=false
cleanup() {
  if [[ $complete == true ]]; then
    rm -rf -- "$output/.scratch"
  else
    rm -rf -- "$output"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
scratch="$output/.scratch"
mkdir -- "$scratch" "$scratch/home" "$scratch/tmp" "$output/assets"
export_env=(
  "PATH=$HOME/.local/node24/bin:$HOME/.bun/bin:$PATH"
  "HOME=$scratch/home" "TMPDIR=$scratch/tmp"
  APP_VARIANT=dev EXPO_PUBLIC_ENV=dev EXPO_NO_DOTENV=1
  CI=1 EXPO_OFFLINE=1 EXPO_NO_TELEMETRY=1
)
if [[ $1 == comradia ]]; then
  export_env+=(EXPO_PUBLIC_FIREBASE_EMULATOR_HOST=127.0.0.1)
fi

# Resolve from the app so both app-local installs and Bun workspace layouts work.
expo=$(env -i "${export_env[@]}" node -p 'require.resolve("expo/bin/cli")')
react_native=$(env -i "${export_env[@]}" node -p 'require("path").dirname(require.resolve("react-native/package.json"))')
hermes="$react_native/sdks/hermesc/linux64-bin/hermesc"
[[ -x "$hermes" ]] || fail "installed React Native has no Linux Hermes compiler: $hermes"

# Expo resolves the iOS entry from package.json and uses the app's Metro config.
env -i "${export_env[@]}" node "$expo" export:embed --platform ios --dev false \
  --max-workers 2 --bundle-output "$scratch/main.js" --assets-dest "$output/assets"
# Match React Native's release bundling step with its own compiler.
env -i "${export_env[@]}" "$hermes" -O -emit-binary -out "$output/main.jsbundle" "$scratch/main.js"
magic=$(od -An -tx1 -N8 -- "$output/main.jsbundle" | tr -d '[:space:]')
[[ $magic == c61fbc03c103191f ]] || fail "bundle is missing the Hermes bytecode header"
complete=true
