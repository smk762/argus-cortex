---
status: accepted
date: 2026-11-16
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [ci, argus-ci, lint, suite-rules]
---

# 0007. Suite-wide lint rules in argus-ci, with a per-repo baseline that only shrinks

## Context and problem

argus-ci's `python-ci.yml` "runs default ruff only, so nothing stops a fixed class from coming back"
(ai-code-auditor#55). The same classes of bug (path traversal, outbound fetches of request URLs, hand-rolled token
compares, AGPL imports) were being fixed one finding at a time, in many repos. Turning such a rule on suite-wide at
once would fail every repo that still has old hits.

## Decision drivers

- Eliminate a finding class "across the suite, instead of fixing each finding by hand" (argus-ci#16).
- A fixed class must not come back (ai-code-auditor#55).
- Repos with existing hits must be able to adopt a rule without first fixing all of them (ai-code-auditor#55, the
  ratchet).
- The auditor and CI must agree: "The auditor's `static_tools` runs the same catalogue so findings and CI agree"
  (ai-code-auditor#55).
- A noisy rule costs more than it catches: acceptance is "≤ 1 in 20 hits sampled per rule; a rule over that is fixed
  or dropped" (ai-code-auditor#55).

## Considered options

1. **A tested rule catalogue in argus-ci, run by an opt-in reusable workflow, with a per-repo baseline.** Chosen
   (argus-ci#16).
2. **The catalogue in ai-code-auditor (`config/suite_rules/`).** Left open in ai-code-auditor#55 ("or a directory in
   argus-ci, decided in review"). Rejected: the auditor works beyond Argus, and suite rules belong within the suite
   (argus-cortex#246, the decider in review).
3. **A noisy rule as a bug detector.** Rejected for `silent-except`: "only 2–3 of 20 are real, so it's a
   **convention** rule" (argus-ci#16).

## Decision

- Suite-wide code-shape rules live in argus-ci's `suite-rules/` catalogue, each with an id, a class, a message that
  points at the paved road (ADR-0003), and positive and negative fixtures it is tested against (ai-code-auditor#55,
  argus-ci#16). A repo opts in by calling `suite-rules.yml@v1` (ADR-0006).
- Existing hits go in the repo's `.suite-rules-baseline.json`, keyed "by rule, file and line text, so moved code isn't
  "new"". CI fails on new hits, and on a PR it fails if the baseline grew (argus-ci#16).
- A rule new to a repo's baseline may enter it once (argus-ci#35); a baseline may not stop listing a rule, and may not
  be deleted while the base branch has one (argus-ci#41).
- Before adding or widening a rule, run it over every repo's `origin/dev` and record the false positives in the PR
  (argus-ci CLAUDE.md, "Suite rules").
- A shared rule that can't be a lint rule says which tests hold it instead (SUITE.md, "Shared rules"; argus-ci#19).
- ai-code-auditor runs argus-ci's own checker on the catalogue from argus-ci's `dev`, so its findings match CI
  (ai-code-auditor CLAUDE.md, "Suite rules (#55)").

## Consequences

- Good: a class fixed once stays fixed in every repo running the job (argus-ci#16).
- Good: each rule's precision is measured before it lands (argus-ci#16 records the hit counts and samples per rule).
- Bad: the ratchet first made it impossible to baseline a new rule's hits through a PR: "no repo could baseline a new
  rule's hits through a PR" (argus-ci#35), and loopholes such as `"rules": []` or a deleted baseline had to be closed
  later (argus-ci#41).
- Bad: the job is opt-in per repo and reaches repos only when `v1` moves (ADR-0006).
- Gaps: some shared rules can't be lint rules and stay **UNENFORCED** suite-wide (SUITE.md, "Shared rules").

## When to revisit

ai-code-auditor#55's acceptance bar: a rule whose sampled hits are more than 1 in 20 false is fixed or dropped.
Nothing is recorded about revisiting the scheme itself.

## Sources

- ai-code-auditor#55 (2026-11-16), "Suite rule catalogue: tested ruff/semgrep rules shipped through argus-ci with a
  ratchet".
- argus-ci#16 (2026-11-16), "Suite rules: tested lint catalogue with a shrinking baseline".
- argus-ci#19, #35, #41; argus-ci CLAUDE.md, "Suite rules".
- SUITE.md, "Shared rules"; ai-code-auditor CLAUDE.md, "Suite rules (#55)".
- argus-cortex#246 (2026-11-29), the decider's review of this record: why the catalogue is in argus-ci.
