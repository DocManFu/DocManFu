#!/usr/bin/env bash
set -euo pipefail
mkdir "$RUNNER_TEMP/node" "$RUNNER_TEMP/npm"
fetch() {
  curl -fsSL --proto '=https' --retry 2 --max-time 120 "https://registry.npmjs.org/$1/-/$1-$2.tgz" -o "$RUNNER_TEMP/$3.tgz"
  test "$(openssl dgst -sha512 -binary "$RUNNER_TEMP/$3.tgz" | openssl base64 -A)" = "$4"
  tar -xzf "$RUNNER_TEMP/$3.tgz" --strip-components=1 -C "$RUNNER_TEMP/$3"
}
fetch node-linux-x64 22.24.0 node 'vZYPlB3Ivt4JXaj4/JyQy3FOgL8BrEwEoNMhjDA5NgzfkuuoYq3alI41jqdAMjOXbTp1Uc4mLtkU4YJFeVkKIw=='
fetch npm 10.9.8 npm 'fYwb6ODSmHkqrJQQaCxY3M2lPf/mpgC7ik0HSzzIwG5CGtabRp4bNqikatvCoT42b5INQSqudVH0R7yVmC9hVg=='
export PATH="$RUNNER_TEMP/node/bin:$PATH"
cd frontend
node "$RUNNER_TEMP/npm/bin/npm-cli.js" ci --no-audit --no-fund
node "$RUNNER_TEMP/npm/bin/npm-cli.js" run check
node "$RUNNER_TEMP/npm/bin/npm-cli.js" run build
cd ..
python3 .github/scripts/web-payload.py frontend/build >> "$GITHUB_OUTPUT"
