---
status: accepted
date: 2026-11-14
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [docs, opsec, publishing]
---

# 0008. dragonhound.dev is the only public copy of the generated docs

## Context and problem

ai-code-auditor generates a DeepWiki of the suite from source, and it reads private repos and internal hosts to do so.
Its plan (ai-code-auditor#8, section 3) was a public copy on dragonhound.dev; a GitHub-wiki pilot was also on the
table. Every extra public copy is another place a private host, path or repo could leak, and another copy to keep in
step with `dev`.

## Decision drivers

- Only public repos are published: "a repo is published only if its name starts with `argus-`, GitHub reports
  `visibility: public`", and "If the visibility lookup fails, the repo is treated as private" (ai-code-auditor#8,
  section 3).
- The gate fails closed: "The export refuses (never redacts) any page containing private or link-local IPs, home or
  server paths, email addresses, personal names, or a term from the private denylist" (ai-code-auditor#8, section 3).
- Agent and planning files (`CLAUDE.md`, `AGENTS.md`) "are never inputs" (ai-code-auditor#8, section 3).
- Keep generated commits out of the site's history: generate the pages "at site build time instead of committing
  weekly generated pages" (ai-code-auditor#8, comment of 2026-11-14).

## Considered options

1. **One gated public copy, on dragonhound.dev.** Chosen: "Decision (2026-11-14): **no GitHub wikis**. dragonhound.dev
   is the only public copy of the export" (ai-code-auditor#8, comment of 2026-11-14).
2. **GitHub wikis.** Rejected; "the GitHub-wiki pilot is dropped" and wikis were turned off on all argus repos
   (ai-code-auditor#8, same comment). The reason: custom docs offer more control than a GitHub wiki (argus-cortex#246, the
   decider in review).
3. **Copy the export to a server with rsync.** In the original plan (ai-code-auditor#8, section 3); replaced by a
   private bundle repo and a pinned commit once it was found that the site deploys by direct upload, so "there are no
   deploy hooks" (ai-code-auditor#25).

## Decision

- The generated docs have one public copy, on dragonhound.dev. No repo has a GitHub wiki.
- ai-code-auditor builds a self-contained bundle and runs the opsec gate on it, which "refuses whole pages, never
  redacts, fails closed"; the deny-list is never committed (ai-code-auditor#23).
- The bundle is committed to the private `argus-docs` repo by a bot, only when its `bundle_sha256` changed. The site
  pins a bundle commit in `docs.lock.json` and re-runs the deny-list scan at build; "A pin bump on dragonhound-site
  `dev` is the review gate before docs go live" (ai-code-auditor#25).
- Each package's own README and `docs/` reach the public through argus-handbook (docs.dragonhound.dev), imported at
  the package's `dev` HEAD behind an opsec gate (SUITE.md, argus-handbook row). That is why `docs/*.md` here, ADRs
  included, must pass that gate (ADR-0001).

## Consequences

- Good: one gate and one review point stand between generated docs and the public (ai-code-auditor#23, #25).
- Good: a page that fails the gate is refused outright, so a partial leak never ships (ai-code-auditor#8, section 3).
- Bad: a repo with one refused page is left out whole (ai-code-auditor CLAUDE.md, "Wiki and public docs").
- Bad: going live needs a manual pin bump on the site (ai-code-auditor#25).
- Note: argus-handbook's import of package docs is a separate path with its own gate (SUITE.md, argus-handbook row);
  the pin bump is the review gate for the DeepWiki bundle only.

## When to revisit

Not recorded.

## Sources

- ai-code-auditor#8, section 3 ("Public DeepWiki on dragonhound.dev"), and its decision comment of 2026-11-14.
- ai-code-auditor#23 (2026-11-14), "gated public export bundle for dragonhound.dev".
- ai-code-auditor#25 (2026-11-14), "publish the bundle to the private argus-docs repo".
- ai-code-auditor CLAUDE.md, "Wiki and public docs"; SUITE.md, argus-handbook row.
- argus-cortex#246 (2026-11-29), the decider's review of this record: why wikis were rejected.
