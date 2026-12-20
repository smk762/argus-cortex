---
status: proposed
date: 2026-12-11
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, auth, identity, peers]
---

# 0015. A signed user token beside the consumer token, verified by `argus_cortex.auth`

## Context and problem

Services know which consumer service is calling (a named consumer token such as argus-echo's `ECHO_CLONE_TOKENS`, or
one `ARGUS_<PEER>_API_TOKEN` per ADR-0012), but not which person. argus-echo scoped clones per consumer
(smk762/argus-echo#141, option 1). That can't separate two people using the same UI: a clone one person makes in
argus-mask or argus-studio is reachable by everyone else using it. Echo left three questions open "when [a per-user
login] lands": `GET /clones` lists every clone, synthesis takes any `voice_clone_id`, and old clones have no owner.

argus-cortex#327 asks where a user's identity is verified and how it reaches a service. Without one answer each
service would invent its own (a forwarded user id, a session cookie, a JWT with whatever algorithm its library
defaults to), which is the drift ADR-0003 exists to prevent.

## Decision drivers

- Per-consumer scoping can't tell two people apart (smk762/argus-echo#141).
- Identity is checked the same way everywhere, in `argus_cortex.auth` (argus-cortex#327 "Scope to decide"; ADR-0003).
- The login UI is studio's, and each demo UI's that needs one (argus-cortex#327).
- A leaked or compromised consumer, or any one service, must not be able to act as every user. *(This draft.)*
- `/etc/argus` holds only what every argus container may read (ADR-0013), so no signing secret can go there.
- Exports and records name no one; the suite stores an opaque reference instead (`consent:<release_sha256>`,
  `provenance.pseudonymise`).

## Considered options

The two delivery options are argus-cortex#327's. Their details, and option 3, are this draft's.

1. **The UI forwards a signed user token beside its consumer token.** The login backend issues a short-lived token
   signed with its private key. The UI's server sends it as `X-Argus-User` alongside `Authorization: Bearer <consumer
   token>`. The service checks both: the consumer as today, and the user token against the issuer's public key.
   Proposed.
2. **Services verify user tokens directly** (the browser calls services with only a user token). Rejected for now:
   it drops the consumer check that ADR-0012 and echo#141 rely on, and the UIs reach services through their own
   server anyway ("UIs are thin clients", SUITE.md).
3. **The UI forwards an unsigned user id, trusted because the consumer token is.** Rejected: whoever holds one
   consumer token can claim any user, and the service can't tell.
4. **An HMAC key shared by issuer and services.** Rejected: every service holding the key could mint a token for any
   user, and the key couldn't live in `/etc/argus` (ADR-0013).

## Decision

- **Token.** Ed25519-signed, compact, with the algorithm pinned rather than read from the token (no `alg` choice,
  no `none`). Claims: `sub` (an opaque, stable user id, never a name or an email), `aud` (the service it is for),
  `iat`, `exp` at most 15 minutes after `iat`, an optional `roles` list, and `iss` (`argus-user`).
- **Issuer.** The login backend (studio's first) holds the private key in its own variable,
  `ARGUS_<ISSUER>_USER_TOKEN_KEY`, never in the suite file. The public key is suite-wide, in
  `ARGUS_USER_TOKEN_PUBLIC_KEY`, read through `settings.get`. A second public key may be listed while keys rotate.
- **Check.** `argus_cortex.auth.user_identity(audience, *, required=True)` is a FastAPI dependency that verifies
  `X-Argus-User` and returns a `UserIdentity(sub, roles)`. A missing token is `401` when *required*, else `None`. A
  bad signature, the wrong `aud`, or an expired or future token is always `401`. Unset public key: `503`, never open.
  It runs after the consumer check, not instead of it. `auth.issue_user_token(...)` is the issuer's side, for the
  login backend and tests. Both sit behind a `[identity]` extra (`cryptography`).
- **Records** that need user scope store `sub` beside the consumer. Each owning repo decides its own migration and
  first use (echo clones, mask faces and voices, assay roles) in its own ADR.

## Consequences

- Good: one verifier and one token shape for the suite. A stolen consumer token alone no longer reaches one person's
  records. A service can verify tokens but can't mint them.
- Good: echo's three open questions get an answer they can build on (scope `GET /clones` and synthesis by `sub`).
- Bad: a new dependency (`cryptography`) and a key pair to manage, rotate and back up. Losing the private key logs
  everyone out; leaking it lets someone act as any user until the public key is replaced.
- Bad: a 15-minute token means the UI's server refreshes it, and revocation waits for `exp`. There is no deny list.
- Bad: services that take user tokens change in step with the UIs that send them. Until a UI sends `X-Argus-User`,
  its services keep `required=False` and behave as today.

## When to revisit

If a service must be called by a browser directly with no UI server in between (option 2), if revocation within
`exp` becomes necessary, or if the suite adopts an external identity provider (OIDC) whose tokens services could
verify instead.

## Sources

- argus-cortex#327 (the problem, "Scope to decide", the two delivery options).
- smk762/argus-echo#141 (option 1, consumer-scoped clones; the three deferred questions), smk762/argus-echo#121.
- [ADR-0003](0003-paved-roads-for-dangerous-operations.md) (one helper per dangerous operation),
  [ADR-0012](0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md) (consumer
  tokens; "per-caller credentials" as its revisit trigger),
  [ADR-0013](0013-etc-argus-holds-only-what-every-argus-container-may-read.md) (what `/etc/argus` may hold),
  [ADR-0010](0010-name-service-variables-argus-service-and-declare-them.md) (variable names).
- SUITE.md "How they fit" (UIs are thin clients); `argus_cortex.provenance.pseudonymise` and `consent` (opaque refs).
