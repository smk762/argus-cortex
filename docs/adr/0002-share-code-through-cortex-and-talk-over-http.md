---
status: accepted
date: 2026-07-07
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [suite, boundaries, licensing]
---

# 0002. Share code through argus-cortex; talk across repos over HTTP

## Context and problem

The suite is a set of separate repos, one per capability (SUITE.md, "Repos"). Code that several stages need, such as
the target taxonomy, had started out copied between them: cortex's first commit hoisted `TargetProfile` "out of
curator/forge" and calls cortex "the shared foundation the Argus suite stages import instead of copy-pasting"
(`4dea05e`). Some capabilities can't be imported at all without changing a caller's licence: NudeNet is AGPL-3.0
(`f31872a`; argus-ci `suite-rules/catalogue.toml`, `agpl-import`).

By 2026-11-16 the same detector models ran as separate copies in several repos, each with its own thresholds
(argus-cortex#79, argus-cortex#88).

## Decision drivers

- One definition of shared things: `f31872a` hoisted the moderation clients "so every stage shares one client and one
  definition of nudity".
- A fix should reach everyone: "A cortex change ripples into every stage on its next bump" (SUITE.md, "Shared rules").
- Licence: importing an AGPL package "puts this package under the AGPL. Call it over HTTP from its own service"
  (argus-ci `suite-rules/catalogue.toml`, `agpl-import`). For retina, "Callers that only use HTTP stay MIT"
  (argus-cortex#88, Decisions).
- Reusable, modular parts: each capability is its own repo so it can be used on its own (argus-cortex#246, the decider in
  review).
- Agents rebuild what a sibling already does when they can't see it: SUITE.md was added so an agent "knows which
  sibling already does what it is about to build (argus-mask#55 missed darkroom)" (`7bd9bb5`).

## Considered options

1. **Shared code in one library, cortex; detectors and other capabilities behind HTTP.** Chosen (`4dea05e`, `f31872a`,
   argus-cortex#88).
2. **Each stage keeps its own copy.** The state before cortex and retina; rejected because the copies diverge
   (argus-cortex#88's table of copies per capability; `f31872a`).
3. **Run a detector inside the stage that needs it.** Rejected: SUITE.md "Need it? Use it" lists "run a detector
   inside your stage" and "Import InsightFace into the stage" under "Don't"; for NudeNet the licence rules it out
   (`agpl-import`).
4. **Give the shared detector servers policy too.** Rejected for retina: "stateless models with no policy …
   otherwise retina turns into a second curator" (argus-cortex#88, Scope).

5. **One repository for the whole suite (a monorepo).** Not recorded as considered. The split into one repo per
   capability predates cortex; the decider's reason for it, given in review of this record, is a "reusable, modular
   architecture" (argus-cortex#246).

## Decision

- Code two or more repos need lives in argus-cortex and is imported, not copied. SUITE.md's "Need it? Use it" index
  names the cortex module for each need.
- Repos talk to each other over HTTP or a versioned wire schema, never by reading another repo's files (SUITE.md,
  "Shared rules").
- AGPL detectors run as their own services (argus-retina) and are called over HTTP; nothing imports them.
- cortex never imports a stage (cortex CLAUDE.md, "Must never happen").

Enforced by argus-ci suite rules `cortex-copy`, `sibling-checkout-read` and `agpl-import` (argus-ci `bdd9256`,
`b5e36d4`), ruff `TID251` in cortex, and `test_rules::test_cortex_never_imports_a_stage_or_nudenet`.

## Consequences

- Good: one tuned detector and one definition of nudity instead of one per repo (argus-cortex#79, #88).
- Good: callers of AGPL services stay MIT (argus-cortex#88).
- Bad: "a change ripples across the whole suite", so cortex has to be treated "as an API, not a leaf" (cortex
  CLAUDE.md, "What this is"), with committed schemas that break only in a major release (`test_schema_compat`).
- Bad: a cortex fix reaches a stage only on that stage's next cortex bump (SUITE.md, "Shared rules").
- Gaps: lazy imports of optional extras and failing open on a missing service config are enforced in cortex only and
  **UNENFORCED** suite-wide (SUITE.md, "Shared rules", argus-ci#19).

## When to revisit

Not recorded.

## Sources

- argus-cortex `4dea05e` (2026-07-07), "Bootstrap argus-core".
- argus-cortex `f31872a` (2026-10-26), "NudeNet and SingGuard clients over HTTP".
- argus-cortex `7bd9bb5` (2026-11-12), "Add SUITE.md".
- argus-cortex#79 and #88 (shared detector servers, argus-retina).
- argus-ci `b5e36d4` (`agpl-import`, argus-ci#17), `bdd9256` (`cortex-copy`, `sibling-checkout-read`), argus-ci#19.
- SUITE.md, "Shared rules" and "Need it? Use it"; cortex CLAUDE.md, "What this is" and "Must never happen".
- argus-cortex#246 (2026-11-29), the decider's review of this record: the reason for one repo per capability.
