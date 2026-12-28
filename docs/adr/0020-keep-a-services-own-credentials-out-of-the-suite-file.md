---
status: proposed
date: 2026-12-26
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [cortex, settings, security, secrets]
---

# 0020. Read a service's own credentials from its environment only, never the suite file

## Context and problem

ADR-0010 has a service read each setting with `Setting.get()`, which falls back to the suite file. Every Argus container
on a host can read that file (ADR-0013). When the services declared their settings (argus-cortex#409), that fallback
reached credentials that belong to one service.

In argus-mint it let a signing key come from the shared file. An account there also won over the signing key in mint's
own environment, so mint could have signed with a key nobody chose for it (argus-mint#162, fixed in argus-mint#164).

## Decision drivers

- A credential that one service needs should not be taken from a file that every service can read (ADR-0013).
- Advice in a help text does not stop a value that is already in the file.
- What a service reads should still be declared in one list.

## Considered options

1. **Ignore the suite file for such a setting.** Chosen.
2. **Only document that these credentials stay out of the file.** Rejected: a key put there by mistake would be used.
3. **Leave them undeclared and read `os.environ`.** Rejected: they would be missing from `.env.example`, which ADR-0010
   exists to prevent.

## Decision

- A credential that only one service needs, and any setting that picks which credential it uses, is read from that
  service's own process environment. A value in the suite file is ignored.
- It is still declared as a `Setting`, so it appears in `.env.example`, and a test proves that the suite file's value is
  ignored.
- A credential that several services share (the GPU broker's token, a peer's API token) stays in the suite file.
- A service may leave out more than credentials. Today:
  - argus-mint: `ARGUS_MINT_ACCOUNT`, `ARGUS_MINT_SIGNER_KEY`, `ARGUS_MINT_KEYSTORE_DIR` and
    `ARGUS_MINT_KEYSTORE_PASSWORD_FILE`;
  - argus-herald: everything it reads itself but mint's address;
  - vramstoker: everything it reads itself (its ADR-0011 and ADR-0029).

## Consequences

- Good: a signing key or a platform token in the suite file has no effect.
- Bad: each of the three repos has its own small reader, because `Setting` always falls back to the suite file.
- Bad: a value put in the suite file by mistake is ignored without a warning.
- Other services have not been checked against this rule yet.

## When to revisit

When a fourth service needs this: `Setting` should then take a flag for it, and the three readers go.

## Sources

- ADR-0010 (the rule this narrows) and ADR-0013 (who can read the suite file).
- argus-mint#164, argus-herald#132 and vramstoker#339 (the three readers and their tests).
