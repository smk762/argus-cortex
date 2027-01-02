# Architecture decision records

Suite-wide decisions for the Argus suite, one per file, in the MADR format that
[ADR-0001](0001-record-architecture-decisions.md) sets out. A repo's own decisions live in that repo's `docs/adr/`.
SUITE.md's "ADRs" section says when a change needs one.

Start a new record from [`0000-template.md`](0000-template.md) with the next free number, and add it to this table. An
accepted ADR is never edited: a change of mind is a new ADR that supersedes it, and only the old one's `status` and
`superseded-by` change.

| ADR | Title | Status | Date |
|---|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions as MADR ADRs | accepted | 2026-11-28 |
| [0002](0002-share-code-through-cortex-and-talk-over-http.md) | Share code through argus-cortex; talk across repos over HTTP | accepted | 2026-07-07 |
| [0003](0003-paved-roads-for-dangerous-operations.md) | One cortex helper per dangerous operation: `fs`, `net`, `auth`, `limits` | accepted | 2026-11-16 |
| [0004](0004-share-the-gpu-through-one-lease-contract.md) | Share the GPU through one lease contract in cortex | accepted | 2026-10-30 |
| [0005](0005-dev-is-the-default-branch-main-only-takes-releases.md) | `dev` is the default branch; `main` only takes releases | accepted | 2026-11-13 |
| [0006](0006-ci-through-argus-ci-reusable-workflows-pinned-at-v1.md) | CI through argus-ci's reusable workflows, pinned at `@v1` | superseded by [0018](0018-ci-through-argus-ci-pinned-to-a-release-commit.md) | 2026-07-01 |
| [0007](0007-suite-rules-catalogue-with-a-shrinking-baseline.md) | Suite-wide lint rules in argus-ci, with a per-repo baseline that only shrinks | accepted | 2026-11-16 |
| [0008](0008-dragonhound-dev-is-the-only-public-copy-of-the-docs.md) | dragonhound.dev is the only public copy of the generated docs | accepted | 2026-11-14 |
| [0009](0009-containers-read-a-root-owned-group-readable-suite-file.md) | Containers read the suite file as a root-owned, group-readable file from a directory mount | superseded by [0011](0011-refuse-a-suite-file-other-users-can-read-root-owned-too.md) | 2026-11-29 |
| [0010](0010-name-service-variables-argus-service-and-declare-them.md) | Name a service's variables `ARGUS_<SERVICE>_<NAME>`, and generate `.env.example` from declared settings | accepted | 2026-12-02 |
| [0011](0011-refuse-a-suite-file-other-users-can-read-root-owned-too.md) | Refuse a suite file other users can read, root-owned too | accepted | 2026-12-06 |
| [0012](0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md) | Services bind loopback by default; write routes need a service token off loopback | accepted | 2026-12-09 |
| [0013](0013-etc-argus-holds-only-what-every-argus-container-may-read.md) | `/etc/argus` holds only what every argus container may read | accepted | 2026-12-09 |
| [0014](0014-gpu-lock-in-a-group-directory-observed-with-a-soft-cap.md) | Keep the host GPU lock in a `root:argus 3770` directory, and observe holders with a soft cap | accepted | 2026-12-09 |
| [0015](0015-a-signed-user-token-beside-the-consumer-token-verified-in-cortex.md) | A signed user token beside the consumer token, verified by `argus_cortex.auth` | accepted | 2026-12-11 |
| [0016](0016-refuse-a-dns-rebound-host-on-every-http-request.md) | Refuse a DNS-rebound Host on every HTTP request | accepted | 2026-12-19 |
| [0017](0017-run-every-consumers-tests-on-a-cortex-change.md) | Run every consumer's tests on a cortex change | accepted | 2026-12-20 |
| [0018](0018-ci-through-argus-ci-pinned-to-a-release-commit.md) | CI through argus-ci's reusable workflows, pinned to a release's commit | accepted | 2026-12-24 |
| [0019](0019-a-standalone-product-prefixes-variables-with-its-own-name.md) | A standalone product prefixes its variables with its own name | accepted | 2026-12-25 |
| [0020](0020-keep-a-services-own-credentials-out-of-the-suite-file.md) | Read a service's own credentials from its environment only, never the suite file | accepted | 2026-12-26 |
| [0021](0021-share-typescript-through-an-npm-package-in-cortex.md) | Share TypeScript through an npm package in argus-cortex | accepted | 2026-12-28 |
| [0022](0022-give-each-service-its-own-admin-token-outside-the-suite-file.md) | Give each service its own admin token, outside the suite file | accepted | 2026-12-28 |
| [0023](0023-let-hostguard-answer-named-paths-for-any-host.md) | Let `HostGuard` answer named paths for any Host | accepted | 2026-12-29 |
| [0024](0024-always-refuse-a-world-writable-gpu-lock-directory.md) | Always refuse a world-writable GPU lock directory | accepted | 2027-01-01 |
| [0025](0025-an-unusable-suite-file-closes-the-routes-its-token-guards.md) | An unusable suite file closes the routes its token guards | superseded by [0026](0026-keep-a-read-only-switch-on-when-the-suite-file-is-unusable.md) | 2027-01-02 |
| [0026](0026-keep-a-read-only-switch-on-when-the-suite-file-is-unusable.md) | Keep a read-only switch on when the suite file is unusable | accepted | 2027-01-02 |

`0000-template.md` is the template, not a decision.
