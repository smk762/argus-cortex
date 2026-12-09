---
status: proposed
date: 2026-12-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, deployment, peers]
---

# 0012. Services bind loopback by default; write routes need a service token off loopback

## Context and problem

Three services fixed the same audit finding (a write-capable API listening on every interface) on their own, in
three shapes. argus-forge's `serve` now binds `127.0.0.1` and its compose publishes on `${FORGE_BIND:-127.0.0.1}`
(forge ADR-0010). argus-curator publishes on `${CURATOR_BIND:-127.0.0.1}` (curator ADR-0013). argus-lens added a
bearer token, `LENS_API_TOKEN`, that every non-read route needs unless the server binds loopback, as one app-wide
dependency (lens ADR-0020, smk762/argus-lens#242). Its callers then grew their own ways to find that token: mint reads
`ARGUS_MINT_LENS_TOKEN`, else `LENS_API_TOKEN` (smk762/argus-mint#119).

Each service that binds off loopback will need the same token check, and each caller the same lookup. Hand-rolled,
they drift: a different read-method list, an exemption matched on the request path instead of the route, a token read
from `os.environ` so the suite file misses it, a caller that sends the token over plain http.

## Decision drivers

- Audit findings on forge, curator and lens: unauthenticated write routes reachable from the network (forge ADR-0010,
  curator ADR-0013, lens ADR-0020).
- Running a service by hand on loopback has to keep working with no setup (lens ADR-0020 "Decision drivers").
- Inside a container loopback is unreachable through a published port, so the image binds `0.0.0.0` and the port
  mapping decides exposure (forge ADR-0010 "Decision drivers").
- argus-iris reads `/health` and calls `/admin/unload` with the admin token; neither may need a second token (lens
  ADR-0020).
- A value shared by several services belongs in the suite file, read through `settings.get` (CLAUDE.md "Read settings
  through `argus_cortex.settings.get`").
- Credentials never cross plain http to a host nobody allowed (commits 0237caa, ed57e3f; `ARGUS_PLAIN_HTTP_KEY_HOSTS`).

## Considered options

1. **Lift lens's design into cortex**: `server.DEFAULT_BIND`, `is_loopback_host`, an app-wide `api_token`
   dependency and `api_token_required`, plus `peers.peer_token` / `peer_auth_headers` for callers. Chosen.
2. **Bind loopback only, no token** (forge and curator today). Rejected as the whole answer: a service someone binds to
   the LAN (`<SVC>_BIND=0.0.0.0`, or a container on a shared network) is open again.
3. **Always require the token, loopback included** (what lens ADR-0019 did for `/admin/unload`). Rejected as the
   default: a plain `serve` on a laptop would need setup. A service can still get it by passing
   `open_without_token=False`, and an operator by setting the token.
4. **Refuse to start off loopback without a token.** Rejected, as in lens ADR-0020: a service that starts still answers
   `/health` and `/admin/unload`, so the broker keeps seeing it, and the `503` names the variable to set.

## Decision

- **Bind.** A service binds `argus_cortex.server.DEFAULT_BIND` (`127.0.0.1`) unless told otherwise. A container image
  binds `0.0.0.0` inside, and its compose file publishes on `${<SVC>_BIND:-127.0.0.1}:<port>:<port>`.
- **Token on write routes.** `argus_cortex.server.api_token(env_var, *, open_without_token=False, exempt_paths=())` is
  one app-wide FastAPI dependency, built on `auth.bearer`. Reads (`GET`, `HEAD`, `OPTIONS`) pass; so does a route whose
  **template** is in *exempt_paths* (e.g. `/admin/unload`, which keeps its own admin token). Anything else, an unlisted
  method or a WebSocket included, needs `Authorization: Bearer <token>`: a missing or wrong one is `401`. With the
  token set it is required on loopback too. With none set it is `503`, unless *open_without_token*, which the service
  passes as `is_loopback_host(bind)`. The default is closed.
- **Health.** `/health` reports `api_token_required(env_var, open_without_token)`, so a UI asks for the token before a
  refused write.
- **Name.** The token is `ARGUS_<PEER>_API_TOKEN` (`peers.peer_token_env`, e.g. `ARGUS_LENS_API_TOKEN`). It follows
  `peer_env`'s `ARGUS_<PEER>_URL` for the callers and is the service's own `service_env(name, "API_TOKEN")` under
  ADR-0010, so one line in the suite file configures the server and every caller. A service keeps an older name
  (`LENS_API_TOKEN`) by passing a declared `Setting` with it as an alias; `bearer` accepts one too.
- **Callers.** `peers.peer_token(name, *env)` reads the caller's own names first, then `ARGUS_<PEER>_API_TOKEN`, through
  `settings.get`; blank is unset. `peers.peer_auth_headers(name, url, *env)` makes the header, and sends none over plain
  `http://` to a host that is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`, warning once with that variable's
  name. Neither logs the value.
- Checked by `test_api_token` and `test_peer_token` (INVARIANTS.md rows).

## Consequences

- Good: one implementation of the read list, the route-template exemption, the fail-closed default and the
  same-token-on-loopback rule, instead of one per service; a route added later is covered without being named.
- Good: one suite-file line (`ARGUS_LENS_API_TOKEN=...`) reaches lens and every caller using `peer_token`.
- Bad: **a loopback-bound service behind a same-host reverse proxy or tunnel looks loopback to every caller**: with no
  token set, the proxy's callers can write (lens ADR-0020's open question; lens ADR-0019 closed it for `/admin/unload`
  by always requiring that token). Mitigation: set the token. Once it is set it is required on loopback too, so a
  service behind a proxy is closed. A service whose writes are dangerous enough (forge's `/run`) can pass
  `open_without_token=False` and always require it.
- Bad: every caller of a network-bound service breaks until it sends the token. Every Docker deployment needs it too,
  even one published on `127.0.0.1`: the image binds `0.0.0.0` inside, where the containers beside it can reach it
  (lens ADR-0020 "Consequences").
- Neutral: `WriteGuard` still refuses a cross-site write with or without a token, and reads stay open, so `/health`
  and listings remain readable by whoever reaches the port.

## When to revisit

If a proxy-fronted service is found open in practice (then: require the token on loopback by default, as ADR-0019 did
for admin), or if the suite adopts per-caller credentials (mTLS, or a token per caller from argus-iris) instead of one
shared token per service.

## Sources

- argus-forge `docs/adr/0010-bind-loopback-by-default-and-make-every-interface-an-opt-in.md` (smk762/argus-forge#86).
- argus-curator `docs/adr/0013-publish-the-api-on-loopback-and-take-the-gpu-by-override.md`.
- argus-lens `docs/adr/0020-require-an-api-token-for-write-capable-endpoints-off-loopback.md`, smk762/argus-lens#242,
  smk762/argus-lens#238; lens ADR-0019 (`/admin/unload`).
- smk762/argus-mint#119, smk762/argus-mint#122 (mint sends lens its token).
- Commits 0237caa and ed57e3f (`net.plaintext_credential_host`, `ARGUS_PLAIN_HTTP_KEY_HOSTS`).
- [ADR-0010](0010-name-service-variables-argus-service-and-declare-them.md) (variable names), CLAUDE.md "Facts the code
  doesn't make obvious".
