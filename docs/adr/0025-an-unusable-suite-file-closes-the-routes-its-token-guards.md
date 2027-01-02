---
status: accepted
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
  environment and the suite file exists but is refused (ADR-0011), can't be opened, checked or decoded, has a line that
  names the token and doesn't parse, or is named by `ARGUS_ENV_FILE` and isn't there. The same goes for a list
  of consumers that is set, in the file or the environment, but holds no usable pair. No opt-in opens the route.
  `api_token_required` is then true.
- The file's contents stay untrusted: nothing in a refused file is used.
- Unchanged: a token in the environment wins; no file at the default paths and `ARGUS_ENV_FILE=off` are "no file"; a
  safe file without the token is "no token configured". Reads, `/health` included, still answer.
- An error is logged when the check is made, and on refusals at most once every five minutes per variable. It names the
  file, what is wrong, how to fix it and what needs a restart. It never holds a value. The reply names the variable and
  points to the log, without the path.
- The log gives a command in two cases only (`argus_cortex.settings.repair`): `chmod 600` when the process owns the file,
  outside a container, and the file's group is root's or has the owner's number; and `rmdir` for an empty directory in the
  file's place. Who else uses a file can't be seen from one service, so otherwise the log says what is wrong and what the
  service needs, and names `docs/paved-roads.md`, section 3b. That has one recipe per layout, with who each locks out.

### Decided by the maintainer on 2027-01-02

1. The token check fails closed when the suite file is unusable, a damaged one (such as one with NUL bytes) included, as
   long as the log points to the fix.
2. It refuses when the file `ARGUS_ENV_FILE` names doesn't exist.
3. It refuses for a broken symbolic link at a default path of the suite file, or at the directory the file would be in.
4. It refuses when `ARGUS_ENV_FILE` starts with a `~` that can't be expanded.
5. Protection flags go in a separate PR. Until that lands, a read-only switch (`*_READ_ONLY`, a declared setting's old
   names included) that is not in the environment reads as set when the suite file is unusable: `env_flag` returns
   true, so a service that refuses writes when the switch is on keeps refusing them. Nothing in the refused file is
   used; the switch is on because the file cannot say it is off. An error is logged when the switch is read, at most
   once every five minutes per variable, naming the variable and the same fix as a token refusal, never a value. A
   value in the environment still wins, including an explicit off. No file, or a safe file that does not set the
   switch, still reads as unset. Other flags are unchanged. (The first wording of this point, that the switch reads as
   unset, failed open and is withdrawn.)

### Design choices made in the PR

These follow from how cortex reads the file. The maintainer was not asked to decide them one by one.

- It refuses even when the file may have nothing to do with the service's token, since cortex can't tell.
- It refuses on one bad line in a safe file, if that line names the token. The exception: when an earlier good line has
  set the token and a later bad line naming it sets nothing (`NAME: value`, for example), the good line's value stays in
  force. With NUL bytes in the file, it refuses only if the token isn't found in it. Other values in such a file are still
  used.
- It refuses when a list of consumers is set, in the environment too, but has no usable pair. When an unclosed quote
  damages one pair and others in the list are still readable, those keep working and only the damaged pair's token is
  refused (`401`); the whole list is refused (`503`) only when no usable pair is left. Known limit: for such a partly
  readable list in the suite file, the error logged when the check is made still says that the routes answer 503.
- It refuses when a service can't enter the directory where a suite file would be, such as its home directory, until
  `ARGUS_ENV_FILE=off` says that there is none.
- A broken symbolic link at the path `ARGUS_ENV_FILE` names counts as a file that doesn't exist.

Tests: `tests/test_unusable_token_file.py`.

## Consequences

- Good: a token check stays on when its file can't be used.
- Bad: a loopback service that never used a token refuses writes on a host whose suite file is unusable for any reason.
  The common case is a file made by hand under umask 022 or 002, so mode 644 or 664. Cortex already ignored every
  setting in such a file, so the fix in the log restores those too. A file made by `--init` has mode 600.
- Bad: outside the two simple cases, the operator has to read the docs section and choose.
- Bad: a container that mounts the file but can't read it (no `group_add`) is closed too, until it gets the group.
- Bad: a broken symbolic link in the home directory (`~/.config/argus` or the `suite.env` in it) also stops the service
  falling back to `/etc/argus/suite.env`, so it gets none of that file's settings until the link is fixed or removed.

## When to revisit

When the PR for protection flags is written, or if an ordinary setup turns up that can't give the file a
safe mode.

## Sources

- ADR-0011 (what is refused), ADR-0012 (open on loopback without a token).
- `src/argus_cortex/auth.py`, `src/argus_cortex/server.py`, `src/argus_cortex/settings/__init__.py` (`_unusable`),
  `src/argus_cortex/settings/repair.py`.
