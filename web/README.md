# @dragonhound/argus-cortex

Shared TypeScript for the [Argus suite](https://github.com/smk762/argus-cortex)'s web UIs. ES modules with types, no
dependencies, Node 22 or newer. Each module is its own import; there is no root export.

```bash
npm install --save-dev @dragonhound/argus-cortex
```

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
