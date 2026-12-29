# The host GPU lease

How `argus_cortex.gpu`'s `lease` coordinator shares one GPU host between the suite's services: where its lock lives,
who can open it, and what happens when a holder keeps it. The module docstring is the reference; the decisions are
[ADR-0004](adr/0004-share-the-gpu-through-one-lease-contract.md) (one lease contract) and
[ADR-0014](adr/0014-gpu-lock-in-a-group-directory-observed-with-a-soft-cap.md) (this page's directory and hold
behaviour). The broker (vramstoker, `ARGUS_GPU_COORDINATOR=broker`) has its own grant lifetime; this page is about the
host lease, which is also the broker client's fallback while vramstoker can't be reached.

## The lock directory

Every argus GPU process on a host takes one `flock` on one file. Anyone who can open that file can hold it, so it
lives in a directory only the suite's group can enter:

| | Path | Owner | Mode |
|---|---|---|---|
| Directory | `/run/argus-gpu` (`gpu.LOCK_DIR`) | `root:argus` (gid 8120) | `3770`: setgid + sticky, so the file gets group `argus` and another UID cannot unlink a held lock |
| Lock file | `/run/argus-gpu/argus-gpu.lock` | whichever service made it, group `argus` | `0660` (`gpu.LOCK_FILE_MODE`) |

`/run` is a tmpfs, emptied at boot, so a tmpfiles.d line makes the directory (`gpu.TMPFILES_LINE`):

```sh
echo 'd /run/argus-gpu 3770 root argus -' | sudo tee /etc/tmpfiles.d/argus-gpu.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/argus-gpu.conf
```

`python -m argus_cortex.settings --container` prints these steps after the suite file's. The group is the one the
suite file uses ([ADR-0011](adr/0011-refuse-a-suite-file-other-users-can-read-root-owned-too.md)); create it with
`groupadd --gid 8120 argus` if the host doesn't have it yet.

Each GPU service's compose file mounts the directory at the same path and joins the group:

```yaml
    environment:
      - ARGUS_GPU_LEASE_PATH=/run/argus-gpu/argus-gpu.lock
    volumes:
      - ${ARGUS_GPU_LOCK_DIR:-/run/argus-gpu}:/run/argus-gpu
    group_add:
      - "8120"
```

Without `ARGUS_GPU_LEASE_PATH`, the lock is `/run/argus-gpu/argus-gpu.lock` when that directory exists, else
`$XDG_RUNTIME_DIR/argus-gpu.lock` when that directory exists, else `<tempdir>/argus-gpu-<uid>.lock` (a fixed name in a
shared tempdir would let another uid plant or hold the path). That tempdir path is refused by default because its
directory is world-writable (see the rule below; it is only usable with `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR=1`, and is not a
lease a shared host should take). Shared hosts use
`/run/argus-gpu`, mode `3770`, group `argus`. The lease makes the file `0660` when it owns it, whatever
the umask, and narrows a file an older cortex made `0666`. A file that stays open to other users (a pre-existing
`0666` this process does not own, or a chmod that did not stick) is refused, not used. It still refuses a symlink
or anything but a regular file at the lock path. A lock directory every user can write to (the old `/tmp/argus-gpu`,
mode `1777`, or a world-writable temp dir) is refused: any local user could create the lock first and hold it
forever. Set `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR=1` only during cutover; then each coordinator logs one warning that
names this directory.

### Moving from `/tmp/argus-gpu`

`flock` only excludes holders of the **same** file. If some services still use `/tmp/argus-gpu` while others use
`/run/argus-gpu`, both can hold a lease at once. Cut over in one stop:

1. Make `/run/argus-gpu` as above.
2. **Stop every GPU service on the host** (curator, lens, cull, forge, retina's `singguard` and `faces`, and any other
   process that takes the host lease). Do not leave one running on the old path while another is switched.
3. In each of those services' compose files, change the mount's default to
   `${ARGUS_GPU_LOCK_DIR:-/run/argus-gpu}`, or set `ARGUS_GPU_LOCK_DIR=/run/argus-gpu` in its `.env`. Every service on
   the host must name the same directory.
4. Start them again on the new path.
5. **Before removing the old directory**, confirm nothing still holds a lock there, e.g.
   `fuser -v /tmp/argus-gpu/argus-gpu.lock` (or `lsof`) reports no process. Only then remove `/tmp/argus-gpu` and any
   tmpfiles.d line that made it.

## How long a holder keeps it

`ARGUS_GPU_LEASE_TIMEOUT_S` (300 s) bounds the wait for the lock and the VRAM. Nothing ends a lease but its holder:
`flock` has no expiry and no way for a waiter to take the lock, and a lease that expires on its own risks two holders
(ADR-0014). So the host lease observes, and offers a soft cap:

- **The holder says who it is.** Once it has the lock, the holder writes a short record into the lock file: the
  `caller` it passed, its pid, its hostname (a container's id) and when it took the lock. Nothing in it is a secret.
  It clears the file before it lets go. A holder that crashes or is killed cannot clear it, so the record
  can be stale: a waiter treats it as a hint while the lock is held, and the next holder overwrites it.
- **A waiter that times out names it.** `GpuLeaseTimeout`'s message and a warning log line say
  `held by lens-caption (pid 41 on 3f2a9c) for 412s (since 2026-12-09T10:00:00+00:00)`. A pid is the holder's own
  container's. With no record, or one it can't read (a holder on an older cortex, some other program), it says
  `an unknown holder`; reading the record never raises.
- **A soft cap.** `ARGUS_GPU_LEASE_MAX_HOLD_S` (seconds; unset or `0`: no cap). Past it, the holder logs one warning
  naming the caller, from a timer thread that the release cancels: a hung holder never calls back into its lease, so
  only another thread can notice it. Nothing is killed and the lock is not released.
- **Batch work can stop itself.** Every `GpuLease` has `held_s` (seconds since the grant) and `past_max_hold()`
  (`max_hold_s` is the cap, `None` without one), so a long job can let go at its next safe boundary and queue again:

```python
with gpu.lease(caller="faces-batch", min_vram_mb=1500) as lease:
    for image in images:
        embed(image)
        if lease.past_max_hold():
            break   # give the GPU back; the next batch leases again
```

The cap is host-wide like the other `ARGUS_GPU_*` variables: put it in the suite file so every service agrees.
