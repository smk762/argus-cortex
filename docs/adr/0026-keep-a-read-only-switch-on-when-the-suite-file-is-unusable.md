---
status: accepted
date: 2027-01-02
deciders: [smk762]
supersedes: [25]
superseded-by: []
tags: [security, server, settings, cortex]
---

# 0026. Keep a read-only switch on when the suite file is unusable

## Context and problem

ADR-0025 closes a route whose token may sit in a suite file the process cannot use. It left protection flags for a
later record, and until then a read-only switch (`*_READ_ONLY`) that was not in the environment read as unset. A
service that refuses writes when that switch is on then allowed them. Nothing in a refused file is used, so the switch
could not be shown to be off (ADR-0025; `tests/test_settings.py`).

## Decision drivers

- A write protection an operator set must not disappear because the file that holds it cannot be read
  (`tests/test_settings.py`, `test_an_unusable_suite_file_turns_a_read_only_switch_on`).
- The file's contents stay untrusted, as ADR-0025 already requires.
- A value in the environment is what the operator set for this process, and must still win (ADR-0025).

## Considered options

1. **Read the switch as on.** Chosen. Writes that the switch would refuse stay refused.
2. **Read the switch as unset.** Rejected: that is what ADR-0025's interim rule did, and the write went through
   (`tests/test_settings.py`).

## Decision

- ADR-0025 still holds for tokens, for what counts as an unusable file, and for the log of a token refusal. This record
  replaces only its interim rule for protection flags.
- A read-only switch (a name ending in `_READ_ONLY`, a declared setting's old names included) that is not set in the
  environment reads as on when the suite file exists but cannot be used. `env_flag` returns true. Nothing in the
  refused file is used; the switch is on because the file cannot say it is off
  (`src/argus_cortex/settings/__init__.py`, `env_flag`).
- An error is logged when the switch is read, at most once every five minutes per variable. It names the variable and
  the same fix as a token refusal, never a value (`src/argus_cortex/settings/__init__.py`, `_read_only_closed`).
- A value in the environment still wins, including an explicit off. No file, or a safe file that does not set the
  switch, still reads as unset. Other flags are unchanged.

## Consequences

- Good: a service that refuses writes when a read-only switch is on keeps refusing them while the suite file is
  unusable.
- Bad: a switch the file would have left off is on until the file can be read, or until the environment sets it off.
- Bad: the same hosts ADR-0025 already closes for tokens now also refuse those writes.

## When to revisit

If a read-only switch is used for something other than refusing writes, or if an ordinary setup cannot give the file a
safe mode (ADR-0025, "When to revisit").

## Sources

- ADR-0025, the interim rule for protection flags that this record replaces.
- `src/argus_cortex/settings/__init__.py` (`env_flag`, `_read_only_closed`).
- `tests/test_settings.py`, `test_an_unusable_suite_file_turns_a_read_only_switch_on`.
- argus-cortex#525.
