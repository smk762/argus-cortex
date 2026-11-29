---
status: accepted
date: 2026-11-16
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, cortex, paved-roads]
---

# 0003. One cortex helper per dangerous operation: `fs`, `net`, `auth`, `limits`

## Context and problem

Path joins from requests, outbound fetches of caller-supplied URLs, admin token checks and reads of client bodies had
each been written several times across the suite, and the copies "disagree on the details" (`docs/paved-roads.md`):
"whether the root itself is allowed, which spelling of a path is checked, `.match` vs `fullmatch`, hostname vs
resolved-IP checks, fail-open vs fail-closed" (argus-cortex#101).

The suite-rules catalogue (ADR-0007) can flag the unsafe shape, but "A lint rule needs somewhere to send people. The
road has to be the shortest path, because agents take the shortest path" (ai-code-auditor#56).

## Decision drivers

- One behaviour per operation instead of several local ones (argus-cortex#101; `docs/paved-roads.md`).
- The helper must be the easiest route: "one import, one call, no configuration needed for the common case"
  (`docs/paved-roads.md`).
- Agents follow the shortest path (ai-code-auditor#56).

## Considered options

1. **Shared helpers in cortex, each with a design note, a codemod and a lint rule that points at it.** Chosen
   (ai-code-auditor#56; argus-cortex#101, #103, #114; argus-ci `9857ce7`).
2. **Keep the local copies.** Rejected: they disagree on the details above (argus-cortex#101).

Within each helper `docs/paved-roads.md` records the options it rejects and why, for example:

- `fs`: a lexical `..` check ("misses symlinks"); returning the caller's spelling instead of the resolved path;
  `re.match` with `$`, which "lets a trailing newline through".
- `net`: checking the hostname only; checking and then letting the client resolve again ("a race"); automatic
  redirects; honouring environment proxies; an allow-list that switches off pinning.
- `auth`: leaving a route open when its token is unset ("the `fail_open` class"); comparing with `==` ("leaks
  through timing"); middleware instead of a per-route dependency.
- `limits`: rejecting chunked uploads ("breaks real clients"); decoding base64 before checking its length; relying on
  Pillow's default pixel limit, "a warning threshold, not a limit".

Using a third-party library instead of writing the helpers is not recorded as considered.

## Decision

argus-cortex provides `fs` (`safe_join`, `safe_name`, `safe_basename`), `net` (`fetch`, `afetch`), `auth` (`bearer`)
and `limits` (`read_body`, `read_upload`, `decode_base64`, `open_image`; later `open_audio`). All four follow the
rules in `docs/paved-roads.md`: fail closed when safety can't be told, raise one `ValueError` (or `PermissionError`)
subclass per helper whose message never echoes a secret, stay stdlib-first behind extras, and keep property-based
tests for the hostile inputs. Each helper has a codemod (`python -m argus_cortex.codemods`), and argus-ci's suite
rules send people to it (argus-ci `9857ce7`). SUITE.md's "Need it? Use it" rows name them.

## Consequences

- Good: one place to fix a hole for the whole suite; later fixes landed once, for example symlink loops in `fs`
  (`ba3cc13`) and over-long or truncated compressed bodies in `net` (`f487d64`, `d38ae48`).
- Bad: what the helpers don't cover is left to callers: the check-then-use race in `fs` (needs `O_NOFOLLOW`/`openat`),
  and protocols other than http(s) in `net` (`docs/paved-roads.md`, "Not covered").
- Bad: an existing open admin route keeps working only because the codemod passes `open_when_unset=True` explicitly;
  each repo has to remove that by hand (`docs/paved-roads.md`, auth table).
- The bounded-queue helper named in ai-code-auditor#56 was not built; why is not recorded.
- `resident`'s `admin_evict` / `admin_wake` (argus-cortex#203) were added later on the same "import, don't copy"
  basis, but are not part of `docs/paved-roads.md`, and no wider rationale for them is recorded.

## When to revisit

`docs/paved-roads.md` sets the adoption bar: "A helper counts as adopted once two repos use it with the matching
argus-ci suite rule active." A helper that doesn't reach it is worth a second look. Nothing else is recorded.

## Sources

- ai-code-auditor#56 (opened 2026-11-16), "Paved roads in argus-cortex".
- argus-cortex#101 (`docs/paved-roads.md` and `fs`), #103 (`net`, `auth`, `limits`), #114 (codemods), #203
  (`admin_evict`, `admin_wake`).
- `docs/paved-roads.md`, all sections.
- argus-ci `9857ce7`, rule messages pointing at the helpers.
- argus-cortex `ba3cc13`, `f487d64`, `d38ae48` (later fixes).
