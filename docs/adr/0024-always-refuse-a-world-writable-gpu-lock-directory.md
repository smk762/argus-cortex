---
status: accepted
date: 2027-01-01
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [gpu, cortex, security]
---

# 0024. Always refuse a world-writable GPU lock directory

## Context and problem

ADR-0014 refuses a GPU lock directory every local user can write to, because any of them could hold the lock and stall
every GPU job on the host. It kept one way out, `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR=1`, "only during cutover" from
`/tmp/argus-gpu` to `/run/argus-gpu`. It set no end to the cutover, and a diff audit found that nothing makes anyone
unset the variable (pack `pack-argus-cortex-6abded71f1`).

On 2027-01-01 no suite compose file defaults to the old path, and the maintainer's host has moved.

## Decision drivers

- A switch that weakens a guard should not outlive its reason.
- Moving a host is small: one tmpfiles.d line, then restart its GPU services.

## Considered options

1. **Remove the variable.** Chosen.
2. **Keep it.** Rejected: one forgotten line keeps the directory open, with a log warning as the only sign.
3. **Make it expire on a date.** Rejected: leases would start to fail on a calendar day with nothing deployed, which is
   harder to diagnose than a failure at an upgrade.

## Decision

`gpu.LeaseCoordinator` refuses a world-writable lock directory whatever the environment says. The variable is ignored,
and the refusal names `/run/argus-gpu` and its tmpfiles.d line. This replaces ADR-0014's sentence on the variable.
Everything else in ADR-0014 stands. Test:
`test_gpu::test_the_removed_cutover_flag_does_not_open_a_world_writable_lock_directory`.

## Consequences

- Good: a permissive lock directory cannot persist by accident.
- Bad: a host that still relies on the variable gets no GPU lease after upgrading until it moves. The changelog says so.
- argus-retina passes the variable through in `compose.yaml` and reads it in `sidecar.py`; both go in its own PR.

## When to revisit

If a host turns up that cannot have a `root:argus` directory under `/run`.

## Sources

- ADR-0014; `src/argus_cortex/gpu.py` (`_refuse_if_open`); `docs/gpu.md`, "Moving from `/tmp/argus-gpu`".
