---
status: proposed
date: 2026-12-02
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [cortex, settings, naming]
---

# 0010. Name a service's variables `ARGUS_<SERVICE>_<NAME>`, and generate `.env.example` from declared settings

## Context and problem

The suite's services name their variables three ways: `ARGUS_<SVC>_` (mask, mint, puppet, darkroom, retina), a bare
`<SVC>_` (lens, forge, quarry, atlas, survey, iris), and both at once in curator and proof. The same guard has a
different name in each service: `*_CORS_ORIGINS` in 10 services, `*_TRUSTED_HOSTS` in 5, `*_READ_ONLY` in 5
(argus-cortex#209 section 5). A survey of each repo's `dev` on 2026-11-23 found about 580 distinct names.

Each `.env.example` is written by hand, so it can drift from what the code reads. ai-code-auditor's block put
`AI_AUDIT_PUBLIC_BASE_URL` into 14 `.env.example` files, and no service reads it (argus-cortex#209 section 6).

## Decision drivers

- One suite file now feeds every service (`argus_cortex.settings`, ADR-0009). A bare `LENS_` or `FORGE_` name in that
  file does not say it belongs to the suite.
- Peers are already `ARGUS_<PEER>_URL` (`argus_cortex.peers`), and a peer name is a service name. An `ARGUS_<SVC>_`
  prefix fits with them.
- A renamed variable must keep working until each deployment has changed. halo's demo and studio's stack set the old
  names (argus-cortex#209 sections 3 and 5: "Old names stay as aliases").
- A committed generated file with a `--check` has kept the wire schemas in step with the code (`wire.sync_schema`).

## Considered options

1. **`ARGUS_<SERVICE>_<NAME>`, old names kept as aliases, and `.env.example` generated from declared settings.**
2. **Bare `<SERVICE>_<NAME>`.** Rejected: it does not match `ARGUS_<PEER>_URL`, and it does not mark the name as the
   suite's in a shared file or a shell.
3. **Leave the names alone and only document them.** Rejected: the drift this record describes happened while the
   names were documented.

## Decision

A service's own variable is `ARGUS_<SERVICE>_<NAME>`, built with `argus_cortex.settings.service_env(service, name)`.
`service` is the package name without `argus-`. A peer's URL stays `ARGUS_<PEER>_URL`. Cortex's own store variables
(`CORTEX_*`) and third-party names (`HF_TOKEN`, `OTEL_*`) do not change.

A service declares what it reads as a sequence of `argus_cortex.settings.Setting` values. Each gives the name, help
text, a default or example, and the old names as `aliases`. The service reads each value with `Setting.get()`: the
name first, then each alias. A value found under an alias logs a deprecation warning once, naming the variables and
never the value. The service commits `.env.example` written by
`python -m argus_cortex.settings --env-example <module>:<ATTRIBUTE>`, and CI runs the same command with `--check`.

Each repo renames its own variables in its own session. An alias stays for at least one minor release after every
deployment that sets the old name (halo, studio, cull, lightbox, sightline) has moved to the new one.

## Consequences

- Good: the prefix says whose variable it is. A shared guard has the same suffix in every service.
- Good: `.env.example` cannot list a variable the code does not read, or miss one it does.
- Good: a rename breaks nothing on the day it lands, and the warning shows which deployments still use the old name.
- Bad: every bare-prefix service carries aliases for a while, and each rename needs a matching change in the stacks
  that set the old name.
- Bad: a variable read outside `Setting` (with `os.environ`, or by a library) is not in the generated file. Keeping
  everything in the declared list is review's job until argus-ci has a rule for it (argus-ci#53 covers peers only).

## When to revisit

If a rename has to keep its alias for longer than the deployments that set the old name, or if a service cannot
declare a variable as a `Setting`.

## Sources

- argus-cortex#209 sections 5 and 6, and the 2026-11-23 status comment (the survey and the name collisions).
- ADR-0009 (one suite file for every service).
- `src/argus_cortex/peers.py` (`peer_env`), `src/argus_cortex/wire.py` (`sync_schema`).
- `src/argus_cortex/settings/declared.py` and `tests/test_settings_declared.py`.
