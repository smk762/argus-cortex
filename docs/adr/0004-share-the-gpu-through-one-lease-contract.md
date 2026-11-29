---
status: accepted
date: 2026-10-30
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [gpu, cortex, wire]
---

# 0004. Share the GPU through one lease contract in cortex

## Context and problem

Several services run models on the same card: curator's faces and lens's captioning "run on the same card as ComfyUI
and an Ollama-backed SingGuard" (argus-cortex#21). Lens already had its own GPU coordinator, which "accepted
`min_vram_mb` and ignored it" (argus-cortex#21). Without one shared rule, two heavy jobs start together and one runs
out of memory. The goal is "one heavy argus job on a GPU at a time, and only once the card has room for it"
(`src/argus_cortex/gpu.py`, module docstring).

## Decision drivers

- Count tenants that never take the lock: NVML counts every process on the card, "so tenants outside the lock
  (ComfyUI, Ollama) are counted" (cortex CLAUDE.md, "GPU lease lock"; argus-cortex#21).
- Never block forever: "A probe that can't run grants the lease" (cortex CLAUDE.md, "GPU lease lock").
- Reuse what exists: the variable names are "the names lens already reads and are host-wide on purpose"
  (argus-cortex#21).
- Models stay resident after a job, "so free VRAM may stay low and leases time out" (argus-cortex#21, Limits).
- Switching coordinator must cost callers nothing: "a stage switches to it by environment alone", and "Existing
  callers are unaffected" (argus-cortex#78).
- Non-Python services need the contract too: the wire models are committed as JSON Schema "so non-Python clients can
  generate types from them" (`src/argus_cortex/gpu_wire.py`, module docstring).

## Considered options

1. **A host-wide lock plus a free-VRAM wait, `LeaseCoordinator`.** Chosen first (argus-cortex#21, 2026-10-30).
2. **An external broker.** Rejected at first: "the free-VRAM wait does what the suite needs without a broker"
   (argus-cortex#21). Adopted 16 days later as a second implementation of the same protocol, `BrokerCoordinator`,
   which "reserves VRAM instead of taking a snapshot, and evicts idle models to make room" (argus-cortex#78). The
   reasoning for the change of course is not recorded in a public source.
3. **Hooks that free VRAM while a lease waits** (ComfyUI `POST /free`, Ollama `keep_alive: 0`). Deferred: "I'd like to
   see the timeouts happen first" (argus-cortex#21). Broker eviction later covered the need.
4. **Each service keeps its own idle-unload or keep-alive policy.** Rejected: SUITE.md "Need it? Use it" lists "keep
   your own idle-unload or keep-alive policy" and "an idle timer iris cannot see" under "Don't".
5. **A broker client that fails closed.** Rejected: falling back on a transport error, 5xx or missing route is a
   "Must never happen" row in cortex CLAUDE.md. The reason given beyond that is that the client could "land now
   safely; it takes effect when iris ships leases" (ai-code-auditor#51).

## Decision

"One lease contract" means one API every service calls, not one lease per GPU. How many jobs a card runs at once
depends on the coordinator behind it:

- **Local lock (`LeaseCoordinator`):** one argus job at a time on the whole host, whatever the number of cards.
  `ARGUS_GPU_DEVICE` only selects which card NVML probes (`src/argus_cortex/gpu.py`, module docstring).
- **Broker (argus-iris):** each lease is placed on a node and a device (`LeaseStatus.node`, `.device`, the NVML
  index; `src/argus_cortex/gpu_wire.py`) and reserves VRAM, so several leases share one card when they fit
  (argus-cortex#78).

The rules:

- Every service that uses a GPU takes a lease through `argus_cortex.gpu` (`coordinator_from_env()`,
  `lease()`/`alease()`), whatever coordinator sits behind it: none, the local lock, or the broker (argus-iris),
  chosen by environment. A broker URL and token alone select the broker (argus-cortex#204).
- A service wraps its lifetime in `gpu.registered()` / `gpu.aregistered()`, so the broker knows it from startup and
  not from its first lease (argus-cortex#204).
- The local lock is an `flock` on a file every GPU container mounts; a per-container `/tmp` "coordinates nothing"
  (cortex CLAUDE.md, "GPU lease lock").
- The broker client falls back to the local lease on a transport error, 5xx or missing route; other 4xx responses
  raise `BrokerError` (argus-cortex#78; `src/argus_cortex/gpu_broker.py`).
- A service declares its GPU use in a committed `gpu-tenant.yaml` (`gpu-tenant-schema.json`), and a GPU resident
  answers the resident contract (`ResidentHealth`, `/admin/unload`, `/admin/evict`, `/admin/wake`), so the broker
  has one shape to build against (argus-cortex#84, #85).
- `gpu_wire` stays additive within a major (cortex CLAUDE.md, "Contracts owned elsewhere"), checked by
  `test_schema_compat`.

## Consequences

- Good: existing callers kept working when the broker arrived, and an unreachable broker degrades to the local lease
  (argus-cortex#78).
- Good: non-Python services validate against the committed schemas (`gpu-lease-schema.json`,
  `gpu-tenant-schema.json`, `gpu-resident-schema.json`).
- Bad: the local VRAM check "is a snapshot, not a reservation" (argus-cortex#21), and the lock is host-wide, not per
  GPU (README, `argus_cortex.gpu`).
- Bad: a lease is only as good as the footprint a service declares for it: "one scan held ~20 GB on 512 MB leases"
  (argus-curator CLAUDE.md, "Must never happen", argus-curator#189).
- Bad: the contract is served by argus-iris, so a change to `gpu_wire` or the directory models moves in step with that
  repo (cortex CLAUDE.md, "Contracts owned elsewhere").

## When to revisit

Not recorded.

## Sources

- argus-cortex#21 (2026-10-30), "host-wide GPU lease with a free-VRAM wait".
- argus-cortex#78 (2026-11-15), the broker client, lease wire models and tenant manifests.
- argus-cortex#84 and #85 (2026-11-16), `ResidentHealth` replies for the resident contract.
- argus-cortex#204 (2026-11-23), zero-config broker clients that register at startup.
- ai-code-auditor#51, a consumer moving onto the lease.
- cortex CLAUDE.md, "Must never happen", "Facts the code doesn't make obvious"; SUITE.md, "Need it? Use it" (GPU rows).
- `src/argus_cortex/gpu.py`, `gpu_broker.py`, `gpu_wire.py` module docstrings.
