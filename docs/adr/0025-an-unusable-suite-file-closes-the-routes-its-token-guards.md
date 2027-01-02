---
status: proposed
date: 2027-01-02
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, settings, cortex]
---

# 0025. An unusable suite file closes the routes its token guards

## Context and problem

ADR-0012 lets a loopback-bound service run without a token while none is configured. ADR-0011 refuses a suite file with
unsafe permissions and then treats it as no settings. An unusable token file therefore counted as no token configured.
It should refuse instead.

## Decision drivers

- "A file exists but can't be used" is not "no token is configured": the file may hold one.
- Running a service on loopback with no setup must keep working (ADR-0012).
- A refusal is only acceptable if the log tells the operator how to fix it (the maintainer's condition).

## Considered options

1. **Refuse while the file is unusable and the token is not in the environment.** Chosen.
2. **Refuse only if the unsafe file names the token.** Rejected: that relies on the contents of a file cortex doesn't
   trust. A file others can only read could be believed, but then two kinds of unsafe file would need two rules, and the
   fix is one `chmod` either way.
3. **Warn and stay open.** Rejected: nobody has to read the warning.

## Decision

- `bearer`, `admin_bearer`, `consumer_bearer` and `server.api_token` answer `503` when their token is not in the
  environment and the suite file exists but is refused (ADR-0011), can't be opened, checked or decoded, or has a line
  that names the token and doesn't parse. No opt-in opens the route. `api_token_required` is then true.
- The file's contents stay untrusted: nothing in a refused file is used.
- Unchanged: a token in the environment wins; no file, a named file that doesn't exist, and `ARGUS_ENV_FILE=off` are "no
  file"; a safe file without the token is "no token configured". Reads, `/health` included, still answer.
- An error is logged when the check is made, and on refusals at most once every five minutes per variable. It names the
  file, what is wrong and how to fix it. It never holds a value. The reply names the variable and points to the log,
  without the path.
- The log gives a command only where it is right for the state seen: the file's owner, group and mode, the group database,
  and the process's user, groups and container (`argus_cortex.settings.repair`). No command takes a file from another
  owner, or from a group that may be using it. There the log says what the service needs and points to
  `docs/paved-roads.md`, section 3b.

### What goes further than the rule the maintainer approved

The maintainer approved refusing when the file is unusable, if the log points to the fix. These parts are for them to
confirm:

1. It refuses even when the file may have nothing to do with the service's token, since cortex can't tell.
2. It refuses on one bad line in a safe file, if that line names the token. It also refuses when the file holds NUL bytes
   and the token isn't found in it. Other values in such a file are still used.
3. A file named by `ARGUS_ENV_FILE` that doesn't exist still counts as no file, so the service stays open. So does a
   dangling symbolic link.
4. Protection flags are not covered. A read-only switch set only in an unusable file still reads as unset.

Tests: `tests/test_unusable_token_file.py`.

## Consequences

- Good: a token check stays on when its file can't be used.
- Bad: a loopback service that never used a token refuses writes on a host whose suite file is unusable for any reason.
  The common case is a file made by hand under umask 022 or 002, so mode 644 or 664. Cortex already ignored every
  setting in such a file, so the fix in the log restores those too. A file made by `--init` has mode 600.
- Bad: a service with no suite file is closed too if it can't enter the directory where one would be. It can't tell that
  there is none until `ARGUS_ENV_FILE=off` says so.
- Bad: a container that mounts the file but can't read it (no `group_add`) is closed too, until it gets the group.

## When to revisit

If a flag in an unusable file is found to have left a protection off (then: make `env_flag` refuse as well), or if an
ordinary setup turns up that can't give the file a safe mode.

## Sources

- ADR-0011 (what is refused), ADR-0012 (open on loopback without a token).
- `src/argus_cortex/auth.py`, `src/argus_cortex/server.py`, `src/argus_cortex/settings/__init__.py` (`_unusable`),
  `src/argus_cortex/settings/repair.py`.
