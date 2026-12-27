---
status: proposed
date: 2026-12-25
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [cortex, settings, naming]
---

# 0019. A standalone product prefixes its variables with its own name

## Context and problem

ADR-0010 names every service's variables `ARGUS_<SERVICE>_<NAME>`. argus-iris has since become **vramstoker**, a product
that also runs alone on one machine with one GPU. Its ADR-0033 dropped the `argus-` prefix everywhere, and names its
variables `VRAMSTOKER_*`. ADR-0010 would give `ARGUS_VRAMSTOKER_*` and has no exception, so the two accepted records
disagree.

## Decision drivers

- A person who installs one product, not the suite, should not meet the suite's prefix.
- vramstoker already reads two sets of names, `VRAMSTOKER_*` and the old `IRIS_*`.
- An exception should be written down, so that nobody "fixes" it later.

## Considered options

1. **Let a project without the `argus-` prefix use its own name.** Chosen.
2. **`ARGUS_VRAMSTOKER_*`, as ADR-0010 says.** Rejected: a third set of names, for a project that dropped the prefix on
   purpose.

## Decision

- A project whose public name has no `argus-` prefix names its own variables `<PROJECT>_<NAME>`. Today that is
  vramstoker alone.
- What cortex reads for every service keeps its suite-wide name: `ARGUS_GPU_BROKER_URL`, `ARGUS_GPU_BROKER_TOKEN` and
  `ARGUS_<PEER>_URL`.
- The rest of ADR-0010 applies to such a project too: it declares its settings, generates `.env.example` with a
  `--check` in CI, and keeps old names as aliases.

## Consequences

- Good: the variable prefix, the command and the package share one name.
- Bad: `VRAMSTOKER_` in a shell or a shared file does not say that it belongs to the suite.
- Bad: `settings.service_env()` always adds `ARGUS_`, so such a project builds its names itself.

## When to revisit

When another package drops the `argus-` prefix.

## Sources

- ADR-0010 (the rule this narrows) and vramstoker ADR-0033 (the rename).
- vramstoker#339 (its declared settings) and argus-cortex#409 (the rollout).
