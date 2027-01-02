---
status: proposed
date: 2027-01-02
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, settings, cortex]
---

# 0026. A protection switch is on while the suite file is unusable

## Context and problem

ADR-0025 closes a route when the suite file that may hold its token is unusable. A switch such as read-only had the same
gap: set only in an unusable file, it read as its default, off.

## Decision drivers

- "The file can't say" is not "the switch is off".
- For `ALLOW_DELETE` the safe value is off, for `READ_ONLY` it is on, and cortex can't tell the two apart by name.
- A service must stay up for reads and `/health`. Under compose's `restart: unless-stopped`, raising is a crash loop.

## Considered options

1. **A mark on the declared setting, `Setting(..., protects=True)`, that `Setting.get()` honours.** Chosen: every service
   that adopts this declares its switch already, and those that parse the value themselves get it too.
2. **The same, with an `env_flag(name, protects=True)` argument as well.** Rejected: two places to mark one switch, for
   undeclared names that no service uses for a protection.
3. **Raise, as for a mistyped value.** Rejected: see the last driver.

## Decision

Decided by the maintainer on 2027-01-02:

1. Protection switches fail closed: on, while the suite file is unusable and the environment doesn't set them.
2. The log points to the fix.
3. vramstoker's `VRAMSTOKER_REPORT_ONLY` is an exception: the broker keeps enforcing its limits.

Design choices made in the PR:

- "Unusable" is ADR-0025's rule and code, a bad line that names the switch included. So a switch with an unclosed quote is
  on, where an unmarked one is refused with `ValueError`. A mistyped value on a good line is still refused.
- The environment always wins, off included. No file, `ARGUS_ENV_FILE=off` and a readable file without the switch keep the
  default.
- The log names the switch, the fault, the fix and the restart, at most every five minutes, as a switch may be read on
  every request.
- A switch has to be marked. Unmarked ones behave as before.

Tests: `tests/test_protection_switches.py`.

## Consequences

- Good: a read-only service stays read-only when its file can't be read.
- Bad: a service that was never read-only, and marks the switch, refuses writes while the host's suite file is unusable for
  any reason. If it reads the switch at startup, it does so until it is restarted after the fix.
- Bad: a compose file that passes `${NAME:-0}` says "off" in the environment, so this can't help there.

## When to revisit

If a service needs a protection that isn't an on/off switch, such as a cap, to fail closed.

## Sources

- ADR-0025 (what is unusable), `src/argus_cortex/settings/declared.py`, `docs/paved-roads.md` section 3c.
