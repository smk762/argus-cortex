---
status: proposed
date: 2026-12-24
deciders: [smk762]
supersedes: [6]
superseded-by: []
tags: [ci, argus-ci, release, supply-chain]
---

# 0018. CI through argus-ci's reusable workflows, pinned to a release's commit

## Context and problem

ADR-0006 put every repo's CI in argus-ci's reusable workflows, called at a moving `@v1` tag that follows each
backward-compatible release. The tag never moved: it is still v1.0.0. argus-ci held it back because newer suite rules
would have failed callers whose baselines predate them (argus-ci#120). Repos moved to commit pins instead, and argus-ci
has retired the tag (argus-ci ADR-0014). ADR-0006 and SUITE.md still told repos to use `@v1`.

## Decision drivers

- One CI definition for every repo, kept from ADR-0006.
- One moved tag changes every caller at once (argus-ci ADR-0011).
- A wider suite rule can fail a caller, so each repo should take it in a PR of its own (argus-ci ADR-0014).

## Considered options

1. **Call argus-ci at a release's commit SHA.** Chosen.
2. **Keep the moving `@v1` tag of ADR-0006.** Rejected: a release would bring every newer suite rule to its callers with
   no PR to fix the hits in (argus-ci ADR-0014).

## Decision

- Repos call argus-ci's workflows and actions at `@<sha> # v1.MINOR.PATCH`, the commit of a signed release tag
  (argus-ci ADR-0013). Never at `@v1`.
- A repo takes a new release by merging a PR that raises the pin. Dependabot opens it where the repo has a
  `github-actions` entry; elsewhere it is raised by hand.
- `release.yml` stays top-level in each repo, because PyPI refuses trusted publishing from a reusable workflow. This is
  unchanged from ADR-0006.

ADR-0007 still says `suite-rules.yml@v1`; read it as a pinned call. The rest of ADR-0007 stands.

## Consequences

- Good: a release changes no repo until that repo merges a PR, and CI on that PR shows any new hits.
- Bad: a fix in argus-ci reaches the suite one PR per repo, so repos can sit on different releases.
- Bad: a repo without Dependabot stays on its pin until someone raises it.

## When to revisit

When argus-ci cuts `v2.0.0`, or if repos need a CI fix faster than their own PRs bring it.

## Sources

- ADR-0006 (the shared workflows and top-level `release.yml` kept here, and the `@v1` pin this record replaces).
- argus-ci ADR-0011, ADR-0013 and ADR-0014.
- argus-ci#120 (why `v1` was held back) and argus-ci#206 (retiring it).
