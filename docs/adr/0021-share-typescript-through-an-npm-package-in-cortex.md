---
status: accepted
date: 2026-12-28
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [typescript, npm, release, shared-code]
---

# 0021. Share TypeScript through an npm package in argus-cortex

## Context and problem

ADR-0002 shares code through argus-cortex, but cortex was Python only. The web UIs copied TypeScript from each other
instead: the docs opsec gate, SSE parsers, theme and demo components, and build scripts (argus-ci#237).

The copies drifted. Six repos had their own opsec gate, and each had fixes the others lacked. Two let `/root/` paths
and most link-local IPv6 addresses through, and only two hid a denylisted term inside another finding.

## Decision drivers

- One fix should reach every UI (ADR-0002).
- The wire schemas the UIs read are already cortex's.
- Someone has to release it: cortex already has a tag-driven, tokenless release.

## Considered options

1. **An npm package in cortex, published beside the PyPI one.** Chosen.
2. **An npm package in its own repo.** Rejected: a second release and CI to run for a small amount of code.
3. **Files copied by argus-pkg-template, with a check that they match.** Rejected: every fix is still a pull request per
   repo, and the check only says that copies differ.

## Decision

- `web/` holds `@smk762/argus-cortex`: TypeScript, compiled to ES modules with types, one entry point per module and no
  root export, so a UI loads only what it imports.
- It has no runtime dependencies. React code, when it comes, goes behind its own entry point with React as a peer
  dependency.
- One tag releases both packages at one version. `publish-npm` in `release.yml` uses npm trusted publishing. Nothing
  waits for it, and it doesn't hold back PyPI. A pre-release goes to PyPI only.
- `web/` stays out of the Python packages.
- What moves here is code at least two UIs already copy. The opsec gate is first.

## Consequences

- Good: a gate fix is one change and one version bump per UI, with one table of cases.
- Bad: a TypeScript-only fix needs a cortex release, which rebuilds the stage images too.
- Bad: some npm versions change nothing in `web/`, because every cortex release publishes one.
- Bad: npm needs a package to exist before it can be trusted to publish, so the first version goes up by hand.

## When to revisit

When TypeScript fixes regularly can't wait for the next cortex release: move `web/` to its own repo and keep the
package name.

## Sources

- argus-ci#245 (the options), argus-ci#237 (the copies).
- ADR-0002 (share code through cortex), ADR-0018 (`release.yml` stays top-level).
- `scripts/opsec.mjs` in argus-cull, argus-proof, argus-quarry, argus-safelight, argus-studio and argus-handbook, on
  each repo's `dev` on 2026-12-28.
- npm, "Trusted publishing for npm packages": <https://docs.npmjs.com/trusted-publishers>.
