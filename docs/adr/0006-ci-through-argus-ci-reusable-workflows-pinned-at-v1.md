---
status: superseded
date: 2026-07-01
deciders: [smk762]
supersedes: []
superseded-by: [18]
tags: [ci, argus-ci, release]
---

# 0006. CI through argus-ci's reusable workflows, pinned at `@v1`

## Context and problem

Each Python repo in the suite needs the same CI: uv, ruff, pytest and a build. Copied into each repo, those
definitions drift. argus-ci's first commit made `python-ci.yml` a reusable workflow, "parameterized via workflow_call
inputs so argus-curator / argus-lens (and future repos) share one CI definition" (argus-ci `55d4dbe`). Shared CI raises
a second question: how consumers pick up changes without being broken by them.

## Decision drivers

- One CI definition for every repo (argus-ci `55d4dbe`): a "reusable architecture" (argus-cortex#246, the decider in review).
- A change to it reaches everyone: "Editing a file here changes CI for every consumer at once" (argus-ci CLAUDE.md,
  "What this is").
- Consumers must not break silently: "The `workflow_call` inputs and secrets are a public API" (argus-ci CLAUDE.md,
  "What this is").
- PyPI trusted publishing can't run inside a reusable workflow (argus-ci `55d4dbe`): "the OIDC `job_workflow_ref` check
  rejects it" (argus-ci README, "Why release/publish is not here").

## Considered options

1. **Reusable workflows in argus-ci, called at a moving major tag.** Chosen (argus-ci `55d4dbe`, README
   "Versioning").
2. **The release and publish workflow as a reusable workflow too.** Rejected because PyPI refuses it (argus-ci
   `55d4dbe`; README, "Why release/publish is not here"). Each repo keeps a top-level `release.yml` from
   argus-pkg-template instead, "Top-level (non-reusable) on purpose" (this repo's `.github/workflows/release.yml`).

Pinning consumers to a commit sha or an exact version instead of a moving major tag is not recorded as considered.

## Decision

- Repos call argus-ci's workflows (`python-ci.yml`, `suite-check.yml`, `docs-check.yml`, `suite-rules.yml`,
  `bombadil.yml`) at `@v1` (argus-ci README).
- `v1` moves to the latest backward-compatible commit; a breaking change to inputs cuts a new major tag and leaves
  `v1` where it is (argus-ci README, "Versioning"; CLAUDE.md, "Releasing").
- Moving `v1` "is a fleet change, so dry-run it from one consumer's branch first" (argus-ci CLAUDE.md, "Releasing").
- `release.yml` stays top-level in each repo, kept in step with `copier update` from argus-pkg-template.

argus-ci's `self-check.yml` (`scripts/check_workflows.py`) compares every reusable workflow with `v1` and fails if an
input or secret is lost, an input's type changes, or a required input is added; "A deliberate break must set `BASE` to
the new major in the same PR" (argus-ci#18).

## Consequences

- Good: one place to change CI for the suite, and consumers don't edit their workflows to pick up a fix.
- Bad: a change reaches consumers only when `v1` moves: "Consumers only see this once `v1` moves" (argus-ci#18).
- Bad: a bad move of `v1` breaks every consumer at once, which is why it is dry-run first (argus-ci CLAUDE.md,
  "Releasing").
- Bad: `release.yml` is copied into every repo and kept in step only by `copier update`.

## When to revisit

Not recorded. A breaking change to an input is the recorded trigger for a new major tag, not for revisiting the
scheme.

## Sources

- argus-ci `55d4dbe` (2026-07-01), "Reusable python-ci workflow for the Argus suite".
- argus-ci#1 (2026-07-22), the release procedure in CLAUDE.md.
- argus-ci#18 (2026-11-16), the workflow self-check against `v1`.
- argus-ci README, "Versioning" and "Why release/publish is not here"; argus-ci CLAUDE.md, "What this is" and
  "Releasing".
- argus-cortex `.github/workflows/ci.yml` and `release.yml`.
- argus-cortex#246 (2026-11-29), the decider's review of this record: reuse as the reason for the scheme.
