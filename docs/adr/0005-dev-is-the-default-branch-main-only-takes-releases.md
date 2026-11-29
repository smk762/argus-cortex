---
status: accepted
date: 2026-11-13
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [git, process, release]
---

# 0005. `dev` is the default branch; `main` only takes releases

## Context and problem

In argus-studio, `main` and `dev` had drifted apart: "PRs had been opened against both, and main had a direct push
(e0caea7) that duplicated dev's b57b383" (argus-studio#168). CI "only ran on pushes to `main`, so what actually landed
on `dev` after a merge was never tested" (argus-studio#168). The same drift existed elsewhere: "argus-lens `dev` was 54
commits behind `main`" (argus-studio#169).

## Decision drivers

- One branch where work lands and is tested, so PRs don't split between two bases (argus-studio#168).
- CI on the branch PRs actually merge into: argus-cortex#37 moved CI's triggers to `[dev, main]` "so PRs into `dev`
  get CI".
- The same text in every repo, "so agents in each repo read the same text" (ai-code-auditor#10).
- A written rule should have a check: "Each "never / must / only" sentence should either have an enforcing check or be
  marked as judgment" (ai-code-auditor#59).

## Considered options

1. **`dev` takes every PR; `main` only moves forward to a `dev` commit.** Chosen (argus-studio#168, rolled out within
   a day to argus-cortex#37, ai-code-auditor#7 and argus-ci#9).
2. **Merge `main` back into `dev` after a protected release PR.** The first wording asked for this; rejected because
   "A reviewed release PR always leaves its merge commit on `main` alone, so that back-merge would be needed after
   every release" (ai-code-auditor#10). The release merge commit became the one allowed exception instead.

Other branch models (trunk-only, git-flow) are not recorded as considered.

## Decision

- `dev` is the default branch and the base for every PR. Feature branches are cut from `origin/dev` and updated by
  merging `origin/dev`, never `main`.
- Nothing is pushed to `main` and no PR targets it, except the release. A release fast-forwards `main` to a `dev`
  commit that passed CI and tags it, or, where `main` is protected, is a reviewed PR from `dev` into `main`.
- That PR's merge commit may stay on `main`, one commit ahead of `dev` with an identical tree; it is not merged back.
  Anything else on `main` that `dev` lacks is a mistake.

The rule text is the "Branches" section of each repo's `CLAUDE.md` (cortex CLAUDE.md, "Branches"). ai-code-auditor
checks it in CI with `scripts/check_branch_rules.py`: a PR into `main` must come from the repo's own `dev`, and
`main`'s tree must equal its merge base with `dev` (ai-code-auditor#123).

## Consequences

- Good: what lands on `dev` is tested, and releases are a known commit on `dev` (argus-studio#168, argus-cortex#37).
- Bad: once `main` carries a release merge commit it "can no longer fast-forward to `dev`, so later releases go
  through PRs too" (ai-code-auditor#10).
- Bad: the rule is copied into every repo's `CLAUDE.md`, and a stale copy has to be fixed by hand: argus-ci#18 fixed
  text that still told agents to back-merge.
- Gaps: a direct push to `main` "is caught after the fact rather than refused; refusing it needs branch protection"
  (ai-code-auditor#123). The CI check exists in ai-code-auditor only; other repos rely on the written rule.

## When to revisit

Not recorded.

## Sources

- argus-studio#168 (2026-11-13), "Document the dev branch model; run CI on pushes to dev"; argus-studio#169.
- argus-cortex#37, ai-code-auditor#7, argus-ci#9 (the rollout).
- ai-code-auditor#10 (2026-11-13), "Branch rule: allow the release PR's merge commit on main".
- ai-code-auditor#59 and #123 (the CI check); argus-ci#18.
- cortex CLAUDE.md, "Branches".
