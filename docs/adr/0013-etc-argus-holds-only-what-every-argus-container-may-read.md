---
status: proposed
date: 2026-12-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, cortex, settings, containers]
---

# 0013. `/etc/argus` holds only what every argus container may read

## Context and problem

ADR-0009, whose container layout ADR-0011 keeps, has every service mount the whole host directory `/etc/argus`
read-only with `group_add: ["8120"]`, so a replaced `suite.env` reaches running containers. The cost is scope, and it
shows up twice.

The directory: each container can read every file in `/etc/argus`, and with gid 8120 every `argus`-group file there
too, not only `suite.env`. If an operator later keeps another secret there (an admin credential, a per-service key, an
editor's backup), every argus container can read it (argus-cortex#297, from the argus-lens audit).

The file: every container that mounts the directory can read every value in `suite.env`. argus-retina's `faces`
container mounts it for the broker settings and `ARGUS_ADMIN_TOKEN`, and so can also read `HF_TOKEN`, which only
SingGuard's first-start weight fetch needs, as can its model libraries (argus-cortex#308, from the argus-retina audit).
ADR-0009 listed this as a known cost ("every container on the host still sees every shared value") without deciding
what may go in the file.

## Decision drivers

- A replaced suite file must reach a running container without a restart (ADR-0009, "Decision"); a single-file bind
  mount keeps showing the old file.
- A host that holds only `suite.env` in `/etc/argus` is not exposed today (argus-cortex#297); the risk is drift.
- Narrowing the mount means a compose change in every service, released together (argus-cortex#297, option 2;
  argus-cortex#308, options 1 and 2).
- The maintainer chose to document the rule and warn, with no compose change suite-wide (2026-12-09, in the session
  that worked #297 and #308).

## Considered options

1. **Document the rule and warn.** `/etc/argus` holds only `suite.env`, which holds only values every argus container
   may read; the settings loader warns when the directory holds anything else. Chosen.
2. **A dedicated subdirectory** (`/etc/argus/suite/suite.env`, mounting `/etc/argus/suite`). Keeps rotation and
   limits the mount to one directory. Rejected for now: a default-path change with a fallback in cortex, and a compose
   change in every service in one release (argus-cortex#297, option 2), for a directory that holds only `suite.env`
   today.
3. **Scoped files** (`/etc/argus/<scope>.env`, such as `hf.env`, each with its own group or mode and mounted only where
   needed). Rejected for now: per-file groups or mounts mean a compose change in every service whose mounts change, and
   `settings` would read and rank several files (argus-cortex#308, option 1).
4. **Mount only the needed file(s), not the directory.** Rejected: a single-file bind mount loses rotation, the
   property ADR-0009 chose the directory mount for (argus-cortex#308, option 2; ADR-0009, "Decision").
5. **Accept the risk with no warning** (argus-cortex#308, option 3). Rejected as it stands: nothing would tell an
   operator a second file had landed in the mounted directory. Its "record it as a consequence" half is kept below.

## Decision

`/etc/argus` holds only the suite file, `suite.env`. Any other secret, backup or per-service file lives elsewhere.
The suite file holds only values every argus container may hold; a secret only one service needs goes in that
service's own environment or compose secret, not in the suite file.

`argus_cortex.settings.suite_settings()`, the first time in a process that it reads the file at the system path
(`SYSTEM_SUITE_FILE`, `/etc/argus/suite.env`) successfully, lists that directory once (`os.scandir`) and logs one
warning naming every other entry, by name only and never its content (`_warn_about_neighbours`). Every entry counts,
hidden ones, directories and temporary files included: an editor's swap file, a backup or an interrupted atomic
write's temporary file is a full copy of the secrets, and a transient one present at that moment is rare and costs one
log line. The listing never raises and never blocks the read: a directory that cannot be listed is logged at debug
level in runtime `suite_settings()`, because a host or container may deliberately make `/etc/argus` traverse-only
(`0711`/`0751`) so containers can open `suite.env` by name without enumerating the directory, and warning on every
startup would create false alarms on that hardened setup. Interactive checks (`python -m argus_cortex.settings` and
`--as`) report an unlistable directory on stderr so operators see when the drift check did not run. A
suite file anywhere else (a host user's `~/.config/argus`, a path `ARGUS_ENV_FILE` names outside `/etc/argus`) is
not scanned, because no container mounts that directory under this layout.

`python -m argus_cortex.settings --container` says what may live in `/etc/argus` and that every argus container reads
every value in it; `--as` and the default report name any other entry beside the system file. The layout of ADR-0009
as kept by ADR-0011 does not change, and neither do the rules in `_check_owner_only`. This record adds to those two and
supersedes neither.

## Compliance today

Status stays `proposed` on purpose. The directory half of the Decision (only `suite.env` in `/etc/argus`, with the
neighbour warning) is already in force. The file-contents half is **not** yet satisfied on a typical host: `HF_TOKEN`
still lives in `suite.env` and is readable by every argus container that mounts `/etc/argus`, including retina's
`faces` and its model libraries. That is a known, accepted exception until `HF_TOKEN` moves into SingGuard's own
environment in argus-retina (no dated deadline yet; owner: that move in argus-retina). Until that lands, treat the
file-contents rule as aspirational, keep the HF token fine-grained and read-only, and do not treat this ADR as
`accepted`. New single-service secrets must not be added to the suite file in the meantime.

## Consequences

- Good: no compose change anywhere; rotation keeps working.
- Good: a second file in `/etc/argus` shows up in every service's log at startup, by name.
- Bad: every container that mounts `/etc/argus` can read every value in `suite.env`, `HF_TOKEN` included. Accepted for
  now as above; the first follow-up that can move this ADR to `accepted` is moving `HF_TOKEN` out of the suite file
  into SingGuard's own environment in argus-retina.
- Bad: the rule relies on operators; the warning reports drift, it does not prevent it, and it fires once per process,
  so a file added later shows at the next restart.

## When to revisit

When a secret that not every argus container may hold has to be shared by several services on one host, or when the
directory warning is seen in practice. Either makes the subdirectory or scoped-file option worth its compose change.

## Sources

- argus-cortex#297 (the directory scope, options 1 to 3).
- argus-cortex#308 (the file scope, `HF_TOKEN` in retina's `faces`, options 1 to 3).
- ADR-0009 (the layout and its consequences), ADR-0011 (which keeps that layout).
- `src/argus_cortex/settings/__init__.py` (`_warn_about_neighbours`, `_other_entries`, module docstring).
- `src/argus_cortex/settings/__main__.py` (`CONTAINER_STEPS`, `_say_neighbours`).
- `tests/test_settings.py::test_another_entry_in_the_mounted_directory_is_warned_about_once_by_name_never_by_content`,
  `::test_a_directory_that_cannot_be_listed_still_gives_the_settings_and_no_warning`.
