---
status: proposed
date: 2026-12-20
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [suite, ci, compatibility]
---

# 0017. Run every consumer's tests on a cortex change

## Context and problem

Shared code lives in cortex and every Python repo imports it (ADR-0002). Each one pins a released cortex below the
next minor, so a change that breaks a caller shows up only when that caller raises its pin, after the release. An
upload to PyPI can't be replaced.

cortex's own CI compares the committed schemas with the last release (`test_schema_compat`). Nothing runs a consumer,
so a changed signature, default or exception is found repo by repo.

## Decision drivers

- cortex is to be the primary place for anything shared (the decider, 2026-12-20), so its changes have to be safe to
  make.
- The suite stays in separate repos (ADR-0002; the decider, 2026-12-20: "I dont want a monorepo").
- A deliberate break must stay possible, and must not turn every later PR red.

## Considered options

1. **Run each consumer's tests on cortex before and after the change, and fail on what newly breaks.** Chosen.
2. **Move the suite to a monorepo.** Rejected by the decider (2026-12-20).
3. **Leave it to each consumer's pin bump.** The state before this record: the break is found after the release.

## Decision

- `.github/workflows/consumers.yml` runs on a PR that changes cortex's code. For each repo in
  `consumers/consumers.toml` it checks out `dev`, installs it with the pinned cortex overridden, and runs its tests on
  cortex at the PR's base and with the PR merged (`consumers/check.py`).
- A test that passed before and fails, is skipped or is gone after fails that consumer's job. One that already
  failed is only counted.
- A PR into `dev` compares with `dev`. The release PR compares with `main`, so it lists everything broken since the
  last release.
- This is the one CI step that reads another repo's checkout, as an exception to ADR-0002's "never by reading another
  repo's files". It reads it only to run that repo's own tests; no cortex code, build or unit test depends on one.
- A new Python repo in SUITE.md goes in `consumers.toml`, as a consumer or left out with a reason
  (`test_consumers::test_every_python_repo_in_the_suite_map_is_listed_or_left_out_with_a_reason`).

## Consequences

- Good: a cortex PR names the consumers and tests it breaks before it merges.
- Bad: a red job needs a person to tell a deliberate break from a mistake. A deliberate one is merged red, with the
  migration in the changelog.
- Bad: one job per consumer, each running that repo's tests twice.
- Gap: a consumer is covered only as far as its own tests go, on one Python version.
- Gap: UIs use cortex through its schemas, and agent-composer and ai-code-auditor import it but are not in SUITE.md.
  None of them is run.

## When to revisit

When consumers' own flaky tests fail it more often than real breaks do.

## Sources

- ADR-0002; `tests/test_schema_compat.py`; `consumers/check.py`.
- The decider's request of 2026-12-20.
