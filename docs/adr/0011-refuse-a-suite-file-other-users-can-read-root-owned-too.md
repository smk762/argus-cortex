---
status: accepted
date: 2026-12-06
deciders: [smk762]
supersedes: [9]
superseded-by: []
tags: [security, cortex, settings, containers]
---

# 0011. Refuse a suite file other users can read, root-owned too

## Context and problem

ADR-0009 put containers on one suite file, `/etc/argus/suite.env`, owned `root:argus` (gid 8120) with mode 640 and
mounted as a directory, and said the rules in `settings._check_owner_only` do not change. Those rules let a root-owned
file be readable by group *and others*: a root-owned `0444` file was accepted as "a container secret mount".

A root-owned `0444` file on a host is readable by every local account, so any unprivileged user can read the GPU broker
token, the admin token and the store credentials it holds. That contradicts ADR-0009's own driver ("a file other users
on the host can read is never the recommended setup") and the README's promise that no other local user can read it
(pack-argus-cortex-2c143d63bc).

## Decision drivers

- A file other users on the host can read is never the recommended setup (argus-cortex#218, kept from ADR-0009).
- The layout ADR-0009 chose (root-owned, group `argus`, mode 640, directory mount, `group_add: ["8120"]`) already
  serves root and non-root images without any world-readable bit (ADR-0009, "Decision").
- The audit finding above: the `0444` exception turns a mistake into an accepted setup, with no warning.

## Considered options

1. **Refuse any suite file readable by others; keep group-read for a root-owned file only.** Chosen.
2. **Keep accepting a root-owned `0444` file, with a warning.** Rejected: the secrets are still readable by every
   local user, and a warning in a service log is not seen by the person who set the mode.
3. **Keep ADR-0009's rules unchanged.** Rejected by the maintainer on 2026-12-06 in the session that worked the pack.

## Decision

Everything ADR-0009 decided about the container layout stays: `/etc/argus/suite.env`, `root:argus` (gid
`settings.SUITE_GID`, 8120), mode 640, the directory `/etc/argus` mounted read-only, `group_add: ["8120"]`, and
`env_file:` as the fallback for rootless Docker and user-namespace remapping.

What changes is `settings._check_owner_only`: a file readable by others (`mode & 0o004`) is refused whoever owns it,
with a message naming `chmod 640` and `root:argus` for a root-owned file and `chmod 600` otherwise. Only a root-owned
file may be readable by its group. A refused file is a warning and no settings, as before. `python -m
argus_cortex.settings --as` applies the same rule, since it calls `_check_owner_only`.

## Consequences

- Good: no accepted setup exposes the shared secrets to every local user; the README's guarantee holds.
- Bad: a host that mounts the suite file as a root-owned `0444` secret stops reading it on upgrade, and every feature
  it configured is off until the file is `chmod 640` with group `argus` (the CHANGELOG says so under "Upgrading").

## When to revisit

When a supported runtime can only present the suite file world-readable (as ADR-0009 notes for compose `secrets:`
outside swarm), and `env_file:` is not an acceptable fallback there.

## Sources

- ADR-0009 (the layout kept here, and the "rules do not change" sentence this record replaces).
- argus-cortex#218 ("What a fix has to keep").
- ai-code-auditor pack `pack-argus-cortex-2c143d63bc` (the finding).
- `src/argus_cortex/settings/__init__.py` (`_check_owner_only`, module docstring).
- `tests/test_settings.py::test_root_owned_group_file_is_accepted_but_never_a_world_readable_or_writable_one`.
