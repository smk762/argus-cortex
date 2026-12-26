---
status: proposed
date: 2026-12-19
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, dns-rebinding]
---

# 0016. Refuse a DNS-rebound Host on every HTTP request

## Context and problem

`WriteGuard` and `cross_site_refuse` gate unsafe methods only (argus-cortex#381). A page served from a DNS-rebound
name can still read a service bound on loopback or a LAN address: the browser sends the attacker's name as `Host`,
the response is same-origin to that page, and reads need no token. ADR-0012 gates writes, not this read.

argus-curator closed the read for itself in smk762/argus-curator#310 with a local `_HostGuard`. The other services
that use `WriteGuard` had no Host gate (argus-cortex#381). Curator's helpers were a near-copy of cortex's private
ones, and the copies disagreed: curator accepted shorthand IPv4 and stripped a trailing DNS dot; cortex did neither.

## Decision drivers

- A rebound page can read without a write token (argus-cortex#381; ADR-0012 gates writes only).
- One host parse for writes and reads, so the copies cannot drift (argus-cortex#381; suite rule `cortex-copy`).
- Curator already shipped the shorthand-IPv4 and trailing-dot behaviour, and will swap its copy for cortex's
  (smk762/argus-curator#310; argus-cortex#381).
- A service reached by a DNS name has to keep working once that name is listed (argus-cortex#381; smk762/argus-cull#200).

## Considered options

1. **`HostGuard` in `argus_cortex.server`, on every HTTP request, sharing `_host_name` and `_rebind_proof` with
   `cross_site_refuse`.** Chosen (argus-cortex#381).
2. **Leave each service to copy curator's `_HostGuard`.** Rejected: the copies already disagreed on shorthand IPv4
   and a trailing dot (argus-cortex#381).
3. **Keep cortex failing closed on shorthand IPv4.** Rejected for the shared helper: those forms are addresses a
   client used to reach the server, not a name an attacker rebinds, and curator already accepts them
   (smk762/argus-curator#310; argus-cortex#381).

## Decision

- `argus_cortex.server.HostGuard(app, trusted_hosts=())` answers `403` `{"detail": "untrusted Host"}` on every
  `http` scope (and closes every `websocket` scope with code `1008`) unless the `Host` is an IP literal, `localhost`,
  or a name in *trusted_hosts*.
- *trusted_hosts* is the same list `cross_site_refuse` takes. A caller that reaches the service by a DNS name
  lists that name.
- `_host_name` strips trailing DNS dots. `_rebind_proof` accepts `localhost`, a canonical IP literal, and
  shorthand IPv4 that `socket.inet_aton` accepts after a numeric-label check. A DNS name is not proof.
- A missing or unparseable `Host` is refused. Non-HTTP/WebSocket scopes (such as `lifespan`) pass through.
- Checked by `test_server::test_host_guard_refuses_a_rebound_read` and the shorthand and trailing-dot cases beside it
  (INVARIANTS.md).

## Consequences

- Good: one Host gate for the suite, and curator can drop its copy.
- Good: reads and same-host writes agree on which `Host` values are rebind-proof.
- Bad: adopting `HostGuard` is a breaking change for an operator whose clients use a DNS name that is not listed
  (argus-cortex#381; smk762/argus-cull#200). Each service records that in its own release note.
- Gap: a suite rule for `WriteGuard` without `HostGuard` is left to argus-ci (argus-cortex#381).

## When to revisit

When a browser or HTTP stack stops treating shorthand IPv4 as an address, or when a service must accept a `Host`
that is neither an address, `localhost`, nor a listed name.

## Sources

- argus-cortex#381, "Add a Host gate for reads to argus_cortex.server (DNS-rebinding reads); curator has its own copy".
- smk762/argus-curator#310, curator `_HostGuard`.
- smk762/argus-cull#200, compose calling curator by DNS name.
- ADR-0012, write-route token; reads stay open.
