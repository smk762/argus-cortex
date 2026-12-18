---
status: proposed
date: 2026-12-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [gpu, cortex, security]
---

# 0014. Keep the host GPU lock in a `root:argus 3770` directory, and observe holders with a soft cap

## Context and problem

The host GPU lease (`argus_cortex.gpu`, [ADR-0004](0004-share-the-gpu-through-one-lease-contract.md)) shares one
`flock` file between every argus service on a host. The suite convention mounted `${ARGUS_GPU_LOCK_DIR:-/tmp/argus-gpu}`,
created `install -d -m 1777`, and cortex `fchmod`ed the lock file to `0666` so containers running as different UIDs
could open it. So any local user could hold the lock (a host-wide GPU denial of service), delete and recreate it so two
services held "the" lease at once, or lose the directory to a tmp cleaner (argus-cortex#294). The `O_NOFOLLOW` and
`S_ISREG` guards covered the file, not the directory.

Separately, the lease bounds only the wait. Once a process holds the lock nothing limits how long it keeps it: a hung
model call or a debugger left attached holds every argus GPU service on the host, and each waiter just raises
`GpuLeaseTimeout` without saying who it waited for (argus-cortex#296).

## Decision drivers

- One directory every service agrees on: it "isn't fixable in one repo, because every service has to agree on the
  directory" (argus-cortex#294).
- The suite already has a group: the suite file is `root:argus`, gid 8120, and every service's compose already sets
  `group_add: ["8120"]` (argus-cortex#294; [ADR-0011](0011-refuse-a-suite-file-other-users-can-read-root-owned-too.md)).
- `flock` has no stealing: a hard expiry "needs a different primitive (e.g. a lease file with a heartbeat)", which
  "has its own risks: two holders if the heartbeat stalls" (argus-cortex#296, option 3).
- Observing costs nothing at runtime and "makes a stall diagnosable" (argus-cortex#296, option 1).

## Considered options

1. **A `root:argus 3770` directory at `/run/argus-gpu`, made by tmpfiles.d, and a `0660` lock file** (chosen; sticky
   added so another UID in `argus` cannot unlink a held lock and open a fresh inode beside it).
2. **`/var/lib/argus/gpu`** with the same owner and mode (argus-cortex#294). Rejected: a lock needs nothing to survive a
   reboot, and `/run/argus-gpu` is already the path every compose file mounts the directory at inside its containers,
   so with it the host and container paths are the same.
3. **Keep `/tmp/argus-gpu` at `1777`, or a directory owned by one uid** (argus-lens's interim docs). Rejected: `1777`
   is open to every user, and one uid doesn't fit services that run as different users.
4. **For the hold: observe plus a soft cap** (argus-cortex#296 options 1 and 2, chosen).
5. **Hard expiry**: waiters break a lease older than a cap (argus-cortex#296 option 3). Rejected for the reasons above.

## Decision

The lock directory is `/run/argus-gpu` (`gpu.LOCK_DIR`), `root:argus`, mode `3770` (`gpu.LOCK_DIR_MODE`: setgid +
sticky), created at boot by the tmpfiles.d line `d /run/argus-gpu 3770 root argus -` (`gpu.TMPFILES_LINE`). Each GPU
container mounts it at the same path and sets `ARGUS_GPU_LEASE_PATH=/run/argus-gpu/argus-gpu.lock`. The lease opens
the file with mode `0660` and `fchmod`s it to `0660` (`gpu.LOCK_FILE_MODE`) when it owns it, never `0666`; setgid
keeps its group `argus`, and sticky stops another UID from replacing the path under a held flock. A file that is
still open to other users after that (any other-access bit: a pre-existing file this process does not own, or an
`fchmod` that did not stick) is refused, not used. After flock the lease also checks the path still names that
inode and retries if not. `gpu.default_lock_path()` is in `/run/argus-gpu` when that directory exists, else
`$XDG_RUNTIME_DIR/argus-gpu.lock` when that directory exists, else `<tempdir>/argus-gpu-<uid>.lock`. That tempdir
fallback sits in a world-writable directory, so the refusal below applies to it: a lease is not taken there unless
the cutover flag is set. A lease excludes only processes that lock the same file, so a coordinator whose default is
not in `/run/argus-gpu` names its path in one warning, and the timeout names it too. A lock directory every user can
write to is refused (any local user could hold the lock forever), including `<tempdir>` and the old `/tmp/argus-gpu`;
set `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR=1` only during cutover, which keeps the path with one warning per coordinator.
`python -m argus_cortex.settings --container` prints the host steps. The symlink and regular-file guards stay.

For the hold: once it has the lock, the holder writes a record into the lock file (caller, pid, hostname, acquire
time; never a secret) and truncates it before unlocking. A waiter that times out reads it and names the holder and how
long it has held the lock, in its warning log and its `GpuLeaseTimeout`; a record it can't read is "an unknown holder",
never an error. `ARGUS_GPU_LEASE_MAX_HOLD_S` (unset or `0`: no cap) makes the holder log one warning past the cap, from
a timer thread cancelled on release: the holder the cap is for is one that never calls back into its lease. Every
`GpuLease` exposes `held_s` and `past_max_hold()` so batch callers can stop at a safe boundary. Nothing is killed and
no lease is taken away. The broker path is unchanged; its fallback lease carries the cap. Tests:
`test_gpu::test_lock_file_is_group_shared_and_never_world_writable`,
`::test_a_timed_out_waiter_names_the_holder_and_how_long` and the others beside them; `docs/gpu.md` documents both.

## Consequences

- Good: only root and the `argus` group can hold, delete or replace the lock; tmp cleaners and other users can't
  create the directory first. A stalled GPU host says which service holds it and since when.
- Bad: every GPU service's compose changes its mount default in the same release (curator, lens, cull, forge,
  retina's `singguard` and `faces`; argus-lens#217, argus-retina#66), and each host adds a tmpfiles.d line. Until a
  service switches, it and the others lock different files.
- Bad: a holder that hangs still blocks the host until a person acts on the warning; the cap is advisory. A member of
  the `argus` group can still hold the lock or write a misleading record (the record is cleaned before it is logged).

## When to revisit

A hung holder that the warning didn't get fixed in practice, which would argue for a hard expiry on a different
primitive; or the broker becoming the only coordinator, leaving the host lease unused.

## Sources

- argus-cortex#294 and its comments (the directory, the modes, the follow-ups in lens and retina).
- argus-cortex#296 (the three hold options).
- argus-lens#217, argus-retina#66 (the sibling compose changes).
- `src/argus_cortex/gpu.py`, module docstring; `docs/gpu.md`.
