# @dragonhound/argus-cortex

Shared TypeScript for the [Argus suite](https://github.com/smk762/argus-cortex)'s web UIs. ES modules with types, no
dependencies, Node 22.18 or newer. Each module is its own import; there is no root export. Only `demo-strip` needs React.

```bash
npm install --save-dev @dragonhound/argus-cortex
```

Leave out `--save-dev` when the app itself imports it (`sse`, `theme`, `demo-strip`), not only its scripts and tests.

## `@dragonhound/argus-cortex/opsec`

Finds text that shouldn't be published: private and link-local addresses, home and host paths, emails, `user@host`
targets, and terms on a private denylist.

```js
import { denylistFromEnv, opsecFindings } from "@dragonhound/argus-cortex/opsec";

for (const { rule, match, line } of opsecFindings(text, denylistFromEnv(process.env))) {
  console.error(`${file}:${line}: ${rule}: ${match}`);
}
```

- **The denylist is required.** Pass `[]` if there really is none. A finding never prints a term: it names the entry's
  number, and any other finding that overlaps a term is hidden.
- **`denylistFromEnv` fails closed.** It reads `OPSEC_DENYLIST` (comma or newline separated) and throws in GitHub Actions
  when that is empty. Set `OPSEC_NO_DENYLIST=1` for runs that get no secrets, such as a fork's pull request. Pass
  `{ required: true }` to insist elsewhere, or `{ variable: "…" }` to read another name.
- **Options** for `opsecFindings`: `refuseTilde: true` also refuses `~/x`; `userAtHost: false` allows `user@host`.
- **It reads text.** Extract the text of an image or a compressed file first.

[`test/opsec.cases.ts`](test/opsec.cases.ts) lists what it refuses and what it allows. Fix a wrong answer there first.

### Moving from a repo's own `opsec.mjs`

| Was | Now |
|---|---|
| `opsecHits(text, denylist)` with `kind` | `opsecFindings(text, denylist)` with `rule` |
| `DOCS_OPSEC_DENYLIST` (studio, handbook) | `denylistFromEnv(env, { variable: "DOCS_OPSEC_DENYLIST" })` |
| `~/x` refused (proof, quarry) | Allowed; pass `refuseTilde: true` to keep refusing it |
| `you@example.org` refused (cull, proof, quarry, safelight) | Allowed: reserved domains reach no one |
| `user@host` allowed (all but safelight) | Refused; pass `userAtHost: false` to allow it |
| `/root/x` and `fe90::` to `febf::` allowed (studio, handbook) | Refused |
| `/mnt/x` inside `/data/mnt/x` or a URL refused (cull, proof, quarry, safelight) | Allowed |

## `@dragonhound/argus-cortex/sse`

Reads server-sent events from a `fetch` response. `EventSource` only sends GET, and curator and darkroom stream from POST.

```ts
import { readSse } from "@dragonhound/argus-cortex/sse";

if (!response.body) throw new Error("The response had no body.");
await readSse(response.body, ({ event, data }) => {
  if (event === "progress") onProgress(data as Progress);
  else if (event === "error") throw new Error((data as { detail?: string }).detail || "The scan failed.");
});
```

- **Data is JSON.** A frame that isn't (a keep-alive, a proxy's note) is skipped, except an `error`: its text arrives as
  `{ detail: text }`.
- **A last frame with no blank line after it is delivered.** Check that you got the event that ends your stream: one that
  was cut off just stops.
- **Throw from the handler to stop early.** The connection is closed.
- **NDJSON isn't SSE.** Lens's caption streams need their own line reader.

### Moving from a repo's own `sse.ts`

| Was | Now |
|---|---|
| `readSse(response, (event, data) => …)` (cull, safelight) | `readSse(response.body, ({ event, data }) => …)`; check for a missing body first |
| `readSseFrames(body, onFrame)` (studio) | `readSse(body, onFrame)` |
| `parseSseFrames(buffer)` | Not exported: test through `readSse(new Response(text).body!, …)` |
| A last frame with no blank line dropped (cull, safelight) | Delivered |
| Connection left open when the handler throws (cull, safelight) | Closed |
| A non-JSON `error` skipped (safelight, studio) | Delivered as `{ detail: text }` |

## `@dragonhound/argus-cortex/theme`

Reads the light/dark scheme that `dh-theme.js` keeps, for a label or a canvas that has to know it. The app still vendors
and loads that script, which owns the choice, `data-theme` and each toggle's `aria-pressed`.

```tsx
import { effectiveScheme, serverScheme, subscribeScheme } from "@dragonhound/argus-cortex/theme";

const dark = useSyncExternalStore(subscribeScheme, effectiveScheme, serverScheme) === "dark";
```

- **It works without the script.** If `dh-theme.js` didn't load, it reads `data-theme`, then the system's scheme, and
  follows changes to the system's.
- **It never writes the theme.** To change it, use a `[data-dh-theme-toggle]` button or `window.dhTheme.set()`, which this
  module types.
- **`effectiveScheme` and `subscribeScheme` need a browser.** On a server, use `serverScheme`, which is always light.

### Moving from a repo's own `theme.ts`

| Was | Now |
|---|---|
| `subscribeTheme` (sightline) | `subscribeScheme` |
| Without the script, a change to the system's scheme missed (handbook, safelight, quarry, proof) | Reported |
| Without the script, `data-theme` ignored (all but sightline) | Read before the system's scheme |
| Without `matchMedia`, throws (all but safelight, quarry, proof) | Light |

## `@dragonhound/argus-cortex/demo-strip`

The Dragonhound Labs family bar that the hosted demos carry, as a React 19 component. It has no hooks or handlers, so it
works in server components.

```tsx
import { DemoStrip } from "@dragonhound/argus-cortex/demo-strip";
import { strip } from "../../vendor/dh/dh-strip.mjs";

<DemoStrip strip={strip} current="cull" />
```

- **The app passes its own vendored `strip`**, and loads `dh-strip.css`. A re-sync of those changes the links and labels
  with no release of this package.
- **`current` and `label` are checked** against the strip's own sites and labels.
- **`label`** picks another suffix: `label="browser"` for a demo that computes in the visitor's browser.
- **Whether to show it is the app's decision.** Only the hosted demo should.

### Moving from a repo's own `DemoStrip.tsx`

| Was | Now |
|---|---|
| `current` defaulting to the app's own site | Required. A thin `DemoStrip.tsx` in the app can hold it with `strip` and `label` |
| `strip.labelSuffixes.browser` in the markup (assay) | `label="browser"` |
| `HostedDemoStrip` (lightbox) | Stays in lightbox |

## Develop

```bash
npm ci && npm test   # from web/; builds, type-checks, and tests the compiled output
./smoke.sh           # packs it, installs the tarball and imports it
```

`version` stays `0.0.0-dev`: a release sets it from the tag.

The scope is `@dragonhound`, the npm account that publishes it; the GitHub repository is `smk762/argus-cortex`. ADR-0021
was accepted with the name `@smk762/argus-cortex`, which was never published.

### The first publish

npm can only be told to trust a workflow for a package that exists, so publish the first version by hand, from the
tag it belongs to:

```bash
npm login   # as dragonhound
npm ci && npm version X.Y.Z --no-git-tag-version && npm publish
```

Then, in the package's settings on npmjs.com, add a GitHub Actions trusted publisher: repository `smk762/argus-cortex`,
workflow `release.yml`, environment `npm`. Later tags publish themselves.
