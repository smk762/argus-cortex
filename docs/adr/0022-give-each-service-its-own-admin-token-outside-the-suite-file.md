---
status: proposed
date: 2026-12-28
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [cortex, settings, security, secrets, containers]
---

# 0022. Give each service its own admin token, outside the suite file

## Context and problem

`ARGUS_ADMIN_TOKEN` opens a service's `/admin/*` routes (`argus_cortex.auth`): unload, evict and wake its models.
argus-retina and argus-echo both document it as a value to write once in the suite file. Every container that mounts
`/etc/argus` can read that file (ADR-0013), so a compromise of any one of them gives admin access to every service that
uses the shared token.

ADR-0013 names the token among the values retina's `faces` reads there, but does not say whether it belongs there.
ADR-0020 keeps credentials that several services share in the file, and its examples do not include this one. A diff
audit raised the gap (pack `pack-argus-cortex-62ed8b7300`).

## Decision drivers

- An admin credential should reach the service that checks it and its callers, and nothing else.
- The broker does not need one shared value: it keeps the token each tenant registers with and sends it only to that
  tenant's services (vramstoker ADR-0008, `docs/operating.md`).
- Without a token `/admin/*` answers `503`, so a host that drops the shared value before setting the new ones stops the
  broker from unloading models.

## Considered options

1. **One token per service, in that service's own environment.** Proposed.
2. **Keep one shared token in the suite file and accept the risk.** One line to set and rotate, but any container that
   mounts the directory can then unload or wake every service's models.
3. **Have cortex ignore a suite-file `ARGUS_ADMIN_TOKEN` now.** Not proposed as the first step: hosts that follow
   today's documentation would lose their admin routes on upgrade.

## Decision

- Each service that serves `/admin/*` gets its own `ARGUS_ADMIN_TOKEN` value, in its own `.env` or compose secret.
  The variable keeps its name.
- `ARGUS_ADMIN_TOKEN` does not go in the suite file. It is not a shared value under ADR-0013 or ADR-0020.
- Containers that register as one tenant share one token, as argus-echo's engines must. So do services that one compose
  file hands the same variable, as argus-retina's does for `singguard` and `faces`, until it names two.
- A caller other than the broker is given the token of the service it calls, in the caller's own environment.

No cortex code changes: `settings.get` already prefers a service's environment to the suite file, and
`coordinator_from_env` registers whichever token it finds. On a host, set each service's token first, restart the
services (recreate the containers) so they register it, then delete the line from the suite file.

## Consequences

- Good: a compromised container no longer learns other services' admin tokens from the suite file.
- Bad: one token per service to create and rotate, and a restart to rotate one that is set in the environment.
- Bad: nothing enforces it. A value left in the suite file still works for any service that has none of its own.
- Until the services' documentation changes, it contradicts this record: argus-retina (`README.md`, `compose.yaml`) and
  argus-echo (`README.md`, `.env.example`) recommend the suite file for this token, and argus-proof can read a copy of
  echo's from there (`src/argus_proof/backends/echo.py`).

## When to revisit

When every service's documentation has moved: cortex could then ignore or warn about the suite file's value (option 3).

## Sources

- ADR-0013 (who can read the suite file), ADR-0020 (which credentials stay in it).
- `src/argus_cortex/auth.py`, `src/argus_cortex/gpu.py` (`coordinator_from_env`).
- vramstoker `docs/adr/0008-place-a-registered-service-from-the-agents-inventory.md`, `docs/operating.md`.
- argus-retina `README.md`, `compose.yaml`; argus-echo `README.md`, `.env.example`;
  argus-proof `src/argus_proof/backends/echo.py`.
