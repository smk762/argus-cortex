---
status: superseded
date: 2026-11-29
deciders: [smk762]
supersedes: []
superseded-by: [11]
tags: [security, cortex, settings, containers]
---

# 0009. Containers read the suite file as a root-owned, group-readable file from a directory mount

## Context and problem

`argus_cortex.settings` reads one suite file and refuses it unless it belongs to the process's user or to root, nobody
else can write it, and nobody else can read it unless root owns it. Its docs told a container to bind-mount the host
user's file at `/etc/argus/suite.env`.

A bind mount keeps the host file's owner and mode, so that advice worked for no image. A non-root image cannot open
the host user's mode-600 file (argus-cortex#218, found in argus-puppet#9). An image that runs as root can open it, and
`settings` then refuses it because it belongs to another uid (argus-cortex#218, comment from argus-mint#80). Adoption
PRs shipped the mount commented out, and the rollout in argus-cortex#209 section 1 stopped.

## Decision drivers

- A file other users on the host can read is never the recommended setup (argus-cortex#218, "What a fix has to keep").
- `settings` still refuses a file someone else can write (argus-cortex#218).
- A host without a suite file still starts (argus-cortex#218).
- One file, not a copy per stack; a rotated token reaches a running container (the module docstring: "Re-read when it
  changes").
- It must cover images that run as root and images that do not (argus-cortex#218, comment).

## Considered options

1. **A root-owned file with a fixed group, mode 640, in a directory mount.** `/etc/argus/suite.env` is `root:argus`
   (gid 8120). Compose mounts the directory `/etc/argus` read-only and adds `group_add: ["8120"]`.
2. **Compose `secrets:` with `uid`/`gid`/`mode`.** Rejected: those fields apply to file-backed secrets only in swarm;
   plain compose bind-mounts the file as it is (argus-cortex#218, option 1).
3. **A per-stack copy owned by the container's uid.** Rejected: a second copy to keep in step, and it needs every
   image to agree on one uid (argus-cortex#218, option 2).
4. **One uid for every suite image.** Rejected: it changes every image, and images that run as root stay refused
   (argus-cortex#218, option 3 and comment).
5. **Pass values through compose `env_file:`.** Rejected as the default: no rotation without a restart, and every
   container holds every shared value (argus-cortex#218, option 4; argus-cortex#209 section 3). Kept as the fallback
   where a root-owned file is not seen as root's (rootless Docker, user-namespace remapping).
6. **Loosen `settings` to accept a file owned by another user when the process's group can read it.** Rejected: option
   1 gets the same result under the rule `settings` already has, so no check is weakened (argus-cortex#218, option 5).

## Decision

On a host that runs containers, the suite file is `/etc/argus/suite.env`, owned by root, group `argus` with the fixed
gid `settings.SUITE_GID` (8120), mode 640. A service's compose file mounts `/etc/argus:/etc/argus:ro` (the directory)
and sets `group_add: ["8120"]`. The host user joins the group and keeps no file of their own, so their shell reads the
same file. `python -m argus_cortex.settings --container` prints these steps, and `--as UID[:GID,...]` says whether a
given container user would read a file. The rules in `_check_owner_only` do not change.

The directory is mounted, not the file: a single-file bind mount keeps showing the old file after it is replaced, and
Docker creates an empty directory when the host has none, so a host with no suite file starts.

## Consequences

- Good: one file for root images, non-root images and the host user; readable only by root and the group; no change to
  what `settings` accepts.
- Good: rotation reaches running containers.
- Bad: setting it up and editing it need root (`sudoedit`).
- Bad: gid 8120 is a suite-wide constant; a host where it is taken must renumber it in every compose file.
- Bad: rootless Docker and user-namespace remapping are not covered and fall back to `env_file`.
- Bad: every container on the host still sees every shared value (argus-cortex#209 section 3 is unchanged).

## When to revisit

When plain compose honours `uid`/`gid`/`mode` on file-backed secrets, or when the suite needs per-service secrets
rather than one shared file (argus-cortex#209 section 3).

## Sources

- argus-cortex#218 (the problem, the constraints and options 1 to 5, and the root-image comment).
- argus-cortex#209 (sections 1 and 3).
- argus-puppet#9, argus-mint#80 (where each half was found).
- `src/argus_cortex/settings/__init__.py` (`_check_owner_only`, module docstring).
- `tests/test_settings.py::test_one_root_owned_group_file_serves_root_and_non_root_images_and_a_host_users_own_file_serves_neither`.
- The PR that adds this record: its body gives the container runs that checked each case.
