---
status: accepted
date: 2026-12-29
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, dns-rebinding]
---

# 0023. Let HostGuard answer named paths for any Host

## Context and problem

ADR-0016 has `argus_cortex.server.HostGuard` refuse an untrusted `Host` on every request. argus-scout keeps its own
guard because the two differ (argus-cortex#475): scout answers `/health` and `/metrics` for any `Host`, allows a request
with no `Host`, and refuses with a `400` that names its setting.

Prometheus scrapes `scout:8400/metrics` by service name. Under cortex's guard that scrape is refused unless `scout` is a
trusted host, and trusting the name opens every other route to it as well.

ADR-0016 already refuses a missing `Host` and answers `403` `{"detail": "untrusted Host"}`. This record adds the
open paths and says why those two stay.

## Decision drivers

- One guard for the suite, so the copies cannot drift (ADR-0016; suite rule `cortex-copy`).
- A service that upgrades without changing its code must not open anything.
- Guards fail closed (SUITE.md "Shared rules").

## Considered options

1. **An `open_paths` option, empty by default.** Chosen (argus-cortex#475).
2. **Have each deployment list its service name in `trusted_hosts`.** Rejected: it opens every route to that name,
   and breaks scout's scrape on upgrade until the operator sets it.
3. **Allow a missing `Host`, as scout does.** Rejected. No browser omits it, so this is not a rebinding hole, but
   HTTP/1.1 requires the header, and a probe that omits it can use an open path.
4. **Answer `400`, as scout does.** Rejected: argus-darkroom and argus-puppet use this guard and test for `403` and
   that exact detail, and argus-curator's own copy answers the same.

## Decision

- `HostGuard(app, trusted_hosts=(), *, open_paths=())` skips the `Host` check for an HTTP request whose path is in
  *open_paths*, including when the `Host` header is missing. The match is exact: no prefixes, and no trailing-slash or
  case folding.
- A websocket is checked on every path, open or not.
- A service opens only paths that hold nothing private, because a DNS-rebound page can read them.
- Outside *open_paths*, a missing `Host` is still refused, and the refusal is still `403` `{"detail": "untrusted Host"}`.
- Everything else in ADR-0016 stands. Checked by the `HostGuard` rows in INVARIANTS.md.

## Consequences

- Good: scout can drop its copy and keep its scrape working.
- Bad: scout's refusal changes from `400` to `403` and no longer names `server.trusted_hosts`, and it starts refusing
  requests with no `Host` outside its open paths. Its release note has to say so.
- Gap: nothing checks that an open path holds nothing private. That is left to review.

## When to revisit

When a service needs to open a family of paths rather than a few exact ones, or has a client that cannot send a `Host`
to a path that is not open.

## Sources

- argus-cortex#475, the comparison with scout's guard.
- ADR-0016, the `Host` rule this adds to.
- argus-scout `src/argus_scout/server/guards.py` (`HostGuard`, `HOST_OPEN_PATHS`).
- argus-darkroom `tests/test_server.py`, argus-puppet `tests/test_must_never.py`, argus-curator `tests/test_server.py`.
