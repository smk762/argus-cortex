#!/usr/bin/env bash
# Pack the package as npm would publish it, install the tarball in an empty project, and use it.
set -euo pipefail
cd "$(dirname "$0")"
dir=$(mktemp -d)
trap 'rm -r "$dir"' EXIT
npm pack --silent --pack-destination "$dir" >/dev/null
tar -tzf "$dir"/*.tgz | sort | tee "$dir/files"
for want in package/LICENSE package/README.md package/dist/opsec.d.ts package/dist/opsec.js package/dist/sse.d.ts package/dist/sse.js package/dist/theme.d.ts package/dist/theme.js package/package.json; do
  grep -qxF "$want" "$dir/files" || { echo "the package lacks $want" >&2; exit 1; }
done
mkdir "$dir/app"
cd "$dir/app"
echo '{"private": true, "type": "module"}' > package.json
npm install --silent --no-audit --no-fund --ignore-scripts ../*.tgz
node --input-type=module -e '
  import { opsecFindings } from "@dragonhound/argus-cortex/opsec";
  const rules = opsecFindings("see /home/alice/x", []).map((f) => f.rule).join();
  if (rules !== "home-path") throw new Error(`expected home-path, got ${rules}`);

  import { readSse } from "@dragonhound/argus-cortex/sse";
  const seen = [];
  await readSse(new Response("event: done\ndata: {}\n\n").body, (frame) => seen.push(frame.event));
  if (seen.join() !== "done") throw new Error(`expected done, got ${seen}`);

  import { serverScheme } from "@dragonhound/argus-cortex/theme";
  if (serverScheme() !== "light") throw new Error(`expected light, got ${serverScheme()}`);
'
echo "ok: the packed package installs and runs"
