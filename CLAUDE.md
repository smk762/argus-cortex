# CLAUDE.md — argus-cortex

This file holds only what no check catches. Rules a check enforces are in [INVARIANTS.md](INVARIANTS.md): a failing
test there names its row. Decisions and their reasons are in [docs/adr/](docs/adr/README.md). How a module works is
in its docstring; [README.md](README.md) is the source of truth for behaviour, so read it before changing a module.

## What this is

The **shared foundation library** of the Argus suite: the target taxonomy, the wire-schema versioning discipline, the
local/remote AI-backend contract and the optional stateful-services layer, kept in one place instead of copied per
repo. Because every stage imports it, **a change ripples across the whole suite**: treat this repo as an API, not a
leaf.

Naming: the working directory is `argus-core`, but the GitHub repo, the PyPI package and the import name are all
**`argus-cortex`** (`src/argus_cortex/`). Don't "fix" the mismatch.

## Argus suite
<!-- argus-suite: keep this block; argus-ci checks for it -->
Cortex owns the suite map, [SUITE.md](SUITE.md), which every repo's CLAUDE.md imports. **Keep it accurate:** a cortex
release that adds or changes a shared module updates its "Need it? Use it" row, and PRs from other repos that update
their own rows land here. Keep it short, because it is loaded into every session in every repo.

@SUITE.md

## Must never happen

Moved to [INVARIANTS.md](INVARIANTS.md): every rule there has a check. A rule about code shape across the suite (a
banned import or API) belongs in argus-ci's `suite-rules/` catalogue rather than a test here.

## Facts the code doesn't make obvious

- **Contracts owned elsewhere.** argus-mask owns the meaning of `provenance` and `consent` fields, and vramstoker serves
  `gpu_wire` and the directory models in `service` (`PeerLookup`, `DirectoryEntry`, `EntryHealth`): change them only in
  step with that repo. `gpu_wire` stays additive within a major. Replies ignore unknown
  fields, but manifests forbid them, so a new manifest field needs the schema regenerated and vramstoker bumped. argus-puppet
  owns `pose_wire`: a new field is a `PUPPET_VERSION` minor released here first, then puppet bumps its cortex pin and
  produces it; renaming or removing one is a new puppet major.
- **GPU lease lock.** Moved to `argus_cortex.gpu`'s docstring: the host-wide `flock` then the NVML wait, the lock file
  on a volume every GPU container mounts, and a probe that can't run grants the lease.
- **Read settings through `argus_cortex.settings.get`, not `os.environ`**, so the suite file works for every variable
  cortex reads. The exceptions are a variable whose blank value means something (`ARGUS_GPU_ADMIN_TOKEN_ENV`) and
  one that describes a single container (`ARGUS_BUILD`, `ARGUS_PEER`). Use made-up variable names in tests, because a
  real one may be exported in the shell and a failed assert would print it.
- The Hypothesis tests in `test_fs.py`, `test_net.py` and `test_limits.py` are the hostile-input spec: keep them
  passing when you change a rule.
- **Versioning** comes from git tags (hatch-vcs). `src/argus_cortex/_version.py` is generated and gitignored; tag
  `vX.Y.Z` to release. No CLI; commands are in the `Makefile` (`make help`). Ruff is pinned to 0.15.16.

## Branches

`dev` is the default branch and the base for every PR. Cut feature branches from `origin/dev` and bring them up to date by merging `origin/dev`, never `main`. Never push work to `main` or open a PR against it, except the release PR from `dev`: `main` must never be ahead of `dev`, with one exception. A release fast-forwards `main` to a `dev` commit that passed CI (`git push origin origin/dev:main`), then tags it. If `main` is protected, the release is a reviewed PR from `dev` into `main`, and merging it leaves a merge commit on `main` alone. That merge commit is the one exception to the rule: it leaves `main` one commit ahead of `dev` with an identical tree. Leave it there and don't merge `main` back into `dev`. Anything else on `main` that `dev` lacks is a mistake (`git diff origin/dev origin/main` must be empty). Once `main` carries such a commit it can't be fast-forwarded, so later releases are PRs too.

## CI / release

A PR that changes `src/` also runs every consumer's tests on cortex before and after it
(`.github/workflows/consumers.yml`, [ADR-0017](docs/adr/0017-run-every-consumers-tests-on-a-cortex-change.md)). A red
consumer job is a break you caused: fix it, or, when it is deliberate, put the migration in the changelog and leave the
merge to a person. To run one locally, build both wheels and see `consumers/check.py`'s docstring.

CI runs via the shared [`argus-ci`](https://github.com/smk762/argus-ci) reusable workflow (ruff + pytest with the `dev`
extra, which installs the real psycopg/qdrant/minio/starlette clients so each store's live driver path is exercised,
not just fakes). Release publishes to PyPI (OIDC trusted publishing) on `v*` tags: **no container image, this is a
library**. The same tag publishes `web/` to npm as `@dragonhound/argus-cortex`
([ADR-0021](docs/adr/0021-share-typescript-through-an-npm-package-in-cortex.md)); its version comes from the tag, so leave
`0.0.0-dev` in `web/package.json`. Scaffolded from [`argus-pkg-template`](https://github.com/smk762/argus-pkg-template); run `copier update`
to pull tooling changes.
