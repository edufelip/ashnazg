#!/usr/bin/env bash
# Exercise a separate disposable Meer DEV app against its local mock server.
set -euo pipefail
umask 077
root=${X86SIM_TRIAL_ROOT:?set the private root}
[[ $root == /* && -O $root && ! -L $root && $(stat -c %a "$root") == 700 ]]
cli=${ASHNAZG_BIN:-ashnazg}
cd "${1:?path to Meer apps/mobile with dependencies installed}"
port=${MOCK_SERVER_PORT:-47319}
[[ $port =~ ^[0-9]{4,5}$ && $port -ge 1024 && $port -le 65535 ]]
base=$root/mapapp/Meer.app
evidence=$(mktemp -d "$root/mock-auth.XXXXXXXX")
stage=$(mktemp -d "$evidence/build.XXXXXXXX")
server=
child=
cleanup() {
  for pid in "$child" "$server"; do
    if [[ -n $pid ]]; then
      kill -TERM "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
  rm -rf -- "$stage"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export TMPDIR=$stage
app=$stage/Meer.app
[[ ! -L $base && ! -L $base/main.jsbundle && ! -L $base/Meer && ! -L $base/assets ]]
cp -a "$base" "$app"
rm -rf -- "$app/assets"
export EXPO_PUBLIC_ENV=dev EXPO_PUBLIC_API_ENV=dev EXPO_NO_DOTENV=1
export MOCK_SERVER_PORT=$port MOCK_SERVER_HOST=127.0.0.1
export MOCK_SERVER_BASE_URL=http://127.0.0.1:$port
export EXPO_PUBLIC_API_BASE_URL=$MOCK_SERVER_BASE_URL EXPO_PUBLIC_ALLOW_LOCAL_API=true
unset EXPO_PUBLIC_E2E_SEEDED_AUTH
node node_modules/@expo/cli/build/bin/cli export:embed --platform ios --dev false \
  --entry-file node_modules/expo/AppEntry.js --max-workers 2 \
  --bundle-output "$stage/entry.js" --assets-dest "$app" >"$evidence/export.log" 2>&1
node_modules/react-native/sdks/hermesc/linux64-bin/hermesc -emit-binary -O \
  -out "$app/main.jsbundle" "$stage/entry.js" >"$evidence/compile.log" 2>&1
grep -aFq "$MOCK_SERVER_BASE_URL" "$app/main.jsbundle"
"$root/state/data/x86sim/app/0.13.1/bin/rcodesign" sign "$app" >"$evidence/sign.log" 2>&1
# The stock fixture accepts any login. Constrain this disposable instance
# to the exact synthetic form data without printing any request bodies.
fixture="$stage/apps/mobile"
mkdir -p "$fixture"
cp -R mock-server "$fixture/"
ln -s "$PWD/src" "$fixture/src"
ln -s "$PWD/assets" "$fixture/assets"
ln -s "$PWD/../../contracts" "$stage/contracts"
ln -s "$PWD/node_modules" "$fixture/node_modules"
python3 - "$fixture/mock-server/server.js" <<'PYTHON'
from pathlib import Path
import sys
path = Path(sys.argv[1])
text = path.read_text()
route = 'app.post("/auth/login", (req, res) => res.json(authResponse()));'
if text.count(route) != 1:
    sys.exit("unexpected fixture login handler")
path.write_text(text.replace(route, """
app.post("/auth/login", (req, res) => {
  if (req.body.email !== "sim@example.invalid" || req.body.password !== "simtest042") {
    return res.status(401).end();
  }
  return res.json(authResponse());
});
"""))
PYTHON
node "$fixture/mock-server/server.js" >"$evidence/server.log" 2>&1 &
server=$!
for attempt in {1..30}; do
  kill -0 "$server"
  curl -q --noproxy '*' --max-time 2 -fsS -o /dev/null "$MOCK_SERVER_BASE_URL/mobile/config" 2>/dev/null && break
  sleep 1
done
kill -0 "$server"
curl -q --noproxy '*' --max-time 2 -fsS -o /dev/null "$MOCK_SERVER_BASE_URL/mobile/config"
"$cli" x86sim trial --app "$app" --mock-auth-port "$port" --wait-for-host 600 &
child=$!
wait "$child"
child=
