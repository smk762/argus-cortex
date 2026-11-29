---
status: accepted
date: 2026-11-28
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [process, docs]
---

# 0001. Record architecture decisions as MADR ADRs

## Context and problem

Of the repos the suite's auditor scans, only argus-halo writes its decisions down (`docs/decisions.md`), and those
entries carry no number, date or status, so a reader can't tell when a decision was made or whether a later one
replaced it (argus-cortex#235, "Why"). Elsewhere the reasoning is scattered across rules tables in each `CLAUDE.md`
(which say what to do, not why), PR bodies, issue threads and SUITE.md, which says what each repo does but not why the
suite is split that way (argus-cortex#235).

Agents copy what they find in a repo. With no decision record they re-open settled questions or quietly reverse them:
a lazy import put back to dodge a cycle, a rebuilt helper that cortex already provides, a different auth default
(argus-cortex#235).

## Decision drivers

- A decision needs a date and a status, so a reader can tell whether it still holds (argus-cortex#235).
- Agents need the reasoning next to the code they change, in git, not in a PR thread (argus-cortex#235).
- `docs/*.md` is published through argus-handbook's opsec gate, so a record must pass that gate (argus-cortex#235,
  "Format"; SUITE.md, argus-handbook row).

## Considered options

1. **One MADR file per decision under `docs/adr/`.** Chosen in argus-cortex#235 ("best practice: MADR, one file per
   decision").
2. **A single decision log per repo, like argus-halo's `docs/decisions.md`.** Not chosen: its entries have no number,
   date or status (argus-cortex#235). The epic converts halo's log into numbered ADRs rather than copying its shape.

No other formats are recorded as considered.

## Decision

- **Location.** `docs/adr/NNNN-kebab-title.md` in the repo the decision belongs to. Suite-wide decisions go in
  argus-cortex, next to SUITE.md. Private repos keep theirs private.
- **Index.** `docs/adr/README.md` lists every ADR with its number, title, status and date.
- **Front matter.** `status` (`proposed`, `accepted`, `superseded` or `deprecated`), `date` (ISO, when the decision was
  made), `deciders`, `supersedes` and `superseded-by` (ADR numbers), `tags`.
- **Sections.** Context and problem; Decision drivers; Considered options, including the rejected ones and why;
  Decision; Consequences, good and bad; When to revisit; Sources. [`0000-template.md`](0000-template.md) is the
  starting point.
- **Immutable once accepted.** A change of mind is a new ADR that supersedes the old one. Only the old one's `status`
  and `superseded-by` may change.
- **Small.** One decision per file, about a page. A decision too big for that is several decisions.
- **Cited.** Every claim and every rejected option cites a PR, issue, commit or file section. What the sources don't
  record is written as "Not recorded", never filled in. Agents may draft an ADR; a person accepts it, so a drafted ADR
  starts as `proposed` (argus-cortex#235, Phase 2 "Per repo").
- **Written with the change.** An agent whose PR makes a decision writes its ADR in the same PR. SUITE.md's "ADRs"
  section lists the changes that need one.

## Consequences

- Good: a decision has a number, date and status, and a reversal is visible as a superseding record.
- Good: agents can check `docs/adr/` before changing something that was decided.
- Bad: one more file per decision to write and review. A backfilled ADR is only as complete as its sources: where the
  reasoning was never written down, the record says so.
- Gaps, each left to argus-cortex#235: argus-pkg-template doesn't ship `docs/adr/` yet; argus-handbook imports only
  top-level `docs/*.md`; nothing yet checks the front matter, the index, immutability or that a triggering PR cites an
  ADR (Phase 3).

## When to revisit

When the Phase 3 checks in argus-cortex#235 have run for a month: if PRs that hit a trigger routinely give a `no-adr`
reason, or proposed ADRs sit unaccepted, the triggers or the format need another look.

## Sources

- argus-cortex#235, "Epic: Architecture decision records — format, backfill and enforcement" (Why, Format, Plan).
- argus-halo `docs/decisions.md`, the one existing decision log.
- SUITE.md, argus-handbook row (the opsec-gated import of `docs/`).
