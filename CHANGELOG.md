# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

**Upgrading, in short:** a host whose GPU services still lock in `/tmp/argus-gpu` must move to `/run/argus-gpu` first
(under Removed). A service whose suite file can't be used now refuses the requests its token
guards, on loopback too: check each host and container first (under Security).

### Security

- An unusable token file refuses instead of counting as no token. When the suite file exists but can't be trusted or read,
  and the token is not in the environment, `api_token`, `bearer`, `admin_bearer` and `consumer_bearer` answer `503`,
  whatever would otherwise let a request through. The service's log names the file, what is wrong and how to fix it
  (ADR-0025, `docs/paved-roads.md` section 3b).
  - **Affected:** a suite file that others can read or write, or that belongs to another user; a container that mounts it
    without `group_add: ["8120"]`; a directory where the file should be; a file that isn't UTF-8 text; a line that names
    the token but isn't `NAME=value`, such as one with an unclosed quote; a list of consumers with no usable
    `name:token` pair, in the environment too.
  - **Also affected, with no suite file at all:** a service that can't enter its home directory, because it can't tell
    whether a file is there. Set `ARGUS_ENV_FILE=off` for it.
  - **Also affected:** a service whose `ARGUS_ENV_FILE` names a file that doesn't exist, or whose suite file is a symbolic
    link to nothing. Create the file, or set `ARGUS_ENV_FILE=off`. A `~` in it that can't be expanded no longer raises.
  - **Not affected:** no file at the default paths, `ARGUS_ENV_FILE=off`, or a safe file without the token.
  - **Check before upgrading:** run `python -m argus_cortex.settings` as each service's user. It now
    fails on a line that isn't `NAME=value` and on NUL bytes. For a container, run it inside, or `python -m
    argus_cortex.settings --as <uid>:<gid>,8120` on the host (leave out `8120` if the compose file has no `group_add`),
    which checks the owner, group and mode but not the content.

### Added

- `net.system_resolve`: the resolver `net.fetch` uses by default, public for a `resolve` hook that vets the host first.
  It replaces argus-puppet's copy.
- `fs.count_files`: how many files under a folder have one of the given suffixes, up to a cap, never through a symlink.
  It replaces `_count_images` in argus-curator and argus-lens; lens's copy counted images its tree only linked to.
- `fs.safe_name(error=...)` raises the caller's own exception for a refused name, in place of `require_safe_id` in
  argus-atlas and argus-survey.
- `fs.process_umask`, public for a stage that makes a temporary file itself. **Migration:** argus-curator deletes the copy
  in `export_io.py` and imports this one when it bumps, or its `test_cortex_reuse.py` fails.
- `numeric.positive_int`: an argparse type for a count of 1 or more. It replaces the copies in ai-code-auditor and
  argus-darkroom.
- `numeric.eye_aspect`: how open an eye is, from six face landmarks. It replaces the copies in argus-curator and
  argus-retina.
- `settings.ConfigError`, for a stage's own check of a setting's value. It replaces the classes in argus-mask and
  argus-puppet.
- `settings.get_list`: a comma-separated setting as a list. It replaces `cors_origins` in argus-atlas and
  argus-survey.
- `wire.StrictModel`: a Pydantic base that refuses unknown fields. It replaces the private bases in argus-mask,
  argus-mint and argus-scout.
- `read_json_object`: the object in a JSON file, or `None` when the file is missing or malformed. It replaces the copies
  in ai-code-auditor and argus-atlas. Unlike them it raises when a file is there but can't be read.
- `gpu.YieldingLease`: one lease across a run's steps, given back when the broker asks and taken again on the same node.
  It replaces `TileLeases` in argus-atlas and `SeedLeases` in argus-proof (which takes its first lease on entry:
  `eager=True`).

### Removed

- `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR`, and `gpu.ALLOW_OPEN_LOCK_DIR_VAR`. A GPU lock directory every local user can write
  to is now always refused, so a host that set the variable gets no lease until it moves: "Moving from `/tmp/argus-gpu`"
  in `docs/gpu.md` has the steps (ADR-0024).

## [0.30.0] - 2027-01-01

**Upgrading, in short:** the two new npm modules are opt-in, and the npm package asks for Node 22.18 or newer. A
malformed `Host` is newly refused (under Security).

### Security

- `HostGuard` and `cross_site_refuse` refuse a `Host` with brackets around anything but one IPv6 address. `[v1.lan]`
  matched a trusted `v1.lan`, and before Python 3.12.9 `evil.example[::1]` passed as `::1`.

### Added

- **`@dragonhound/argus-cortex/theme`**, which reads the light/dark scheme `dh-theme.js` keeps. It replaces the copies in
  eight web UIs. When that script didn't load, it follows the system's scheme, which four of them missed (argus-ci#245).
- **`@dragonhound/argus-cortex/demo-strip`**, the family bar on the hosted demos, as a React component. It replaces the
  copies in eight web UIs. React is an optional peer dependency: the other modules don't need it (argus-ci#245).

### Changed

- `@dragonhound/argus-cortex` declares Node 22.18 or newer, up from 22, the first 22.x that runs its TypeScript tests
  without a flag. npm warns on an older one (#512).

### Fixed

- `moderation.transport.request_json` no longer reports a request that could not be made as "a body that is not JSON".
  A URL, or a redirect's, that cannot be parsed or encoded raises the caller's `CheckFailed`, without quoting the URL. A
  header name that cannot be sent raises `ModerationConfigError` (#511).
- `fs.slug_id` keeps the name it makes up within `max_len`, and slugifies `fallback_prefix`. The prefix is cut first, so
  the random suffix stays (#512).

## [0.29.0] - 2026-12-30

**Upgrading, in short:** the new helpers are opt-in. A header or token that cannot be sent is now refused with the
module's own error (under Security), and `taxonomy-schema.json` keeps two defaults in a different place (under Fixed).

### Security

- A header value that cannot be sent (a line break or other control character, a non-ASCII character, or a space at
  either end) is refused before the HTTP client sees it, whose error quoted it, token included (#495).
  `RemoteBackend` raises `BackendError` naming the header. The GPU broker client logs a warning naming the variable,
  then uses the fallback coordinator (broker token) or registers without it (admin token). `net.fetch`, `afetch` and
  `download` raise `UrlRefused`. The moderation transport raises `ModerationConfigError` for a character past
  Latin-1. `tracing.setup` starts nothing, with a warning naming the variable, when `OTEL_EXPORTER_OTLP_HEADERS` or
  `OTEL_EXPORTER_OTLP_TRACES_HEADERS` in the environment holds one, or a pair the exporter cannot read (a quoted
  value, `Authorization: ...`), since the exporter reads them itself and logs it; one from the suite file, or a suite
  file name that is not a header name, is skipped.
  A caller that caught `UnicodeEncodeError` from `net.fetch` or `afetch` for a non-ASCII header gets `UrlRefused`
  instead, naming the header and not the variable it came from (argus-puppet tests for the variable name).
- `net.open_peer` raises `UrlRefused`, and `QdrantVectorStore` raises `StoreError`, for a header value or `api_key` like
  that. Their client's error quoted it too (#499).
- `tracing` also refuses an environment header whose name cannot be sent once decoded, and warns when it skips a header
  from the suite file (#499).
- `AgeClient` reports a URL that cannot be encoded as unavailable, not as a `UnicodeEncodeError`. `net.fetch`, `afetch`,
  `download` and `open_peer` raise `UrlRefused` for one.

### Added

- `net.download`: stream a URL to a file under `net.fetch`'s rules and keep it only when its SHA-256 is the pinned one.
  It replaces argus-curator's `fetch_pinned` and argus-lens's `stream_download` (#447).
- `fs.write_atomic(honour_umask=True)` gives the file the mode a plain `open()` would, in place of `0o600`. The umask is
  read without setting it (#447).

### Fixed

- `taxonomy-schema.json` no longer gives a speech profile the image defaults (`identity`, `sdxl`). The defaults of
  `target_category` and `target_backend`, and the categories each modality takes, are now on `if`/`then`/`else` branches
  (#496). **Migration:** a client that reads either default from `properties` reads it from the branch instead.
- `AgeClient` refuses a curator token that is not printable ASCII (a non-ASCII character, or a line break or other
  control character inside it) before sending anything. `status()` reports it unavailable, and `read()`'s
  `AgeUnavailable` no longer carries the token in its exception chain (#486, argus-puppet#75).
- `fs.slug_id` adds a random suffix to the name it makes up for text with no usable characters. Two in the same second
  used to get the same name.
- `limits.safetensors_metadata` raises `BadInput` for a `__metadata__` that is not an object, such as `null` or `[]`. It
  read an empty one as no metadata.

## [0.28.0] - 2026-12-29

**Upgrading, in short:** the new helpers are opt-in. `AgeClient` now refuses a URL with `user:password@` in it, and a
`token_env` given as one string, when it is built (under Changed).

### Added

- `auth.consumer_bearer` and `auth.ConsumerTokens`: a dependency for routes that must know which service is calling. One
  variable lists `name:token` pairs and the route gets the caller's name; with none configured it answers `503`. It
  replaces the guard argus-echo's Miso, Qwen and XTTS engines each copied (smk762/argus-echo#401).
  `auth.consumer_token_required` is what `/health` reports for such a route.
- `auth.loopback_only` and `auth.published_on_loopback`: the two questions a service asks about its bind, reading
  `ARGUS_PUBLISHED_BIND`.
- `server.api_token(consumers=...)` accepts named consumers' tokens beside the service token, and `open_without_token`
  (also on `api_token_required`) may be a callable read on every request. The defaults are unchanged.
- `consent.consent_id_from`: check the form of a consent record id that a client sent.

### Changed

- `moderation.age.AgeClient` raises `ModerationConfigError` for a URL that carries credentials; it used to accept one
  and then fail every check. **Migration:** take `user:password@` out of the URL and set `ARGUS_CURATOR_API_TOKEN`.
- `AgeClient(token_env=...)` raises `ModerationConfigError` for a single string, which was read letter by letter.
  **Migration:** pass a tuple, `("MY_TOKEN",)`.

### Fixed

- `AgeClient.status()` reports unavailable when curator needs a token and none would be sent, or when one is set but
  withheld over plain HTTP, unless curator says it needs none (#474).
- `AgeClient.read` raises `AgeUnavailable`, not `UnicodeEncodeError`, for a token with a non-ASCII character (#474).
- `moderation.age.parse_age_payload` checks `sources` before the reply, so a bad value is always
  `ModerationConfigError`.
- `limits.read_member` raises `BadInput`, not `OverflowError`, for a zip member whose offset is 2**63 or more. A server
  that turns `ValueError` into a `4xx` answered `500` for one.

## [0.27.0] - 2026-12-29

**Upgrading, in short:** the new helpers are opt-in. A service that uses `HostGuard` now refuses websockets from an
untrusted `Host` (under Security): **if a client opens one by a DNS name, add that name to `trusted_hosts`.**

### Added

- **`@dragonhound/argus-cortex/sse`**, which reads server-sent events from a `fetch` response. It replaces the copies in
  cull, safelight and studio, and has the fixes each of them lacked: a last event with no blank line after it isn't lost,
  a handler that throws closes the connection, and an `error` event that isn't JSON is still reported (argus-ci#245).
- `moderation.age` (`AgeClient`, `AgeReading`, `AgeFace`, `AgePerson`, `AgeStatus`, `AgeUnavailable`,
  `parse_age_payload`, `min_age_from_payload`, `parse_age_years`, `ADULT_AGE`): fail-closed client for
  argus-curator's `POST /faces?body=true` MiVOLO age check, replacing the overlapping copies in argus-puppet and
  argus-darkroom (smk762/argus-puppet#59). It sends curator's token (`ARGUS_CURATOR_API_TOKEN`), and `sources` names
  the estimators whose answer it accepts (`DEFAULT_SOURCES`: `mivolo`).
- `gpu.parse_priority` and `gpu.PRIORITY_HEADER`: read `X-Argus-Priority`, lowered to the highest class a service
  leases at. argus-puppet and argus-darkroom each had a copy.
- `hashing.sha256_cached(path, settled=True)`: don't trust a memo of a file changed in the last 100 ms. A second
  same-size write within one clock tick keeps every part of the cache key, so the old digest can be served for new
  bytes. The default is unchanged.
- `server.HostGuard(open_paths=...)`: exact paths that answer any `Host`, such as `/metrics` scraped by service name.
  Empty by default, so nothing changes for current users. Websockets are always checked (#475, ADR-0023).

### Security

- `HostGuard` checks websockets too, and closes one from an untrusted `Host` with code 1008. It let every websocket through.
- A `Host` with userinfo, a path, whitespace or a bad port is refused. `evil.example@localhost` was read as `localhost`.

### Fixed

- `@dragonhound/argus-cortex/opsec` reports an address whose local part, a domain label, or the number of labels is
  past EMAIL's RFC caps. Those used to pass both the email rule and the `user@host` rule.
- `limits.read_response` holds its deadline when the sender stalls. A read that was already waiting could run on to the
  socket's own timeout; it is now cut to the time left. A shorter socket timeout still applies.
- `SerialWorker` starts a new thread when a job kills the old one, instead of leaving the queued jobs waiting for ever.
- `extract_tar` no longer fails with `ExtractError` when it drops a directory symlink that points outside the archive.

## [0.26.0] - 2026-12-28

### Added

- **`@dragonhound/argus-cortex`, an npm package** in `web/`, for the TypeScript the web UIs share. Each release publishes
  it beside the PyPI package, at the same version (ADR-0021, argus-ci#245).
- **`@dragonhound/argus-cortex/opsec`**, the gate that refuses private addresses, home and host paths, emails,
  `user@host` targets and denylisted terms in published docs. It replaces the copies in six web UIs and catches what each
  of them missed. `web/README.md` lists what changes for a repo that moves to it.

## [0.25.0] - 2026-12-28

### Changed

- **`suite_links` lists the GPU broker as `vramstoker`**, its name since its 0.8.0, with its new docs, PyPI, demo and
  GitHub addresses. **Migration:** `link_for("argus-iris")` and the `argus-iris` key in `suite-links.json` are gone;
  use `vramstoker`.
- **`limits.read_response` gives up after 120 seconds** unless told otherwise, as `net.fetch` does; it had no time limit.
  **Migration:** pass `deadline=` for a longer read, or `deadline=None` for no limit.

## [0.24.0] - 2026-12-26

**Upgrading, in short:** the new helpers are opt-in. The private `moderation._http` is gone, and four calls now refuse
what they let through before (under Changed): `moderation.transport.request_json`, `limits.open_audio`,
`pose_wire.PoseSetComparison` and `net.fetch`.

### Removed

- **`argus_cortex.moderation._http`**, the old private name of `moderation.transport`, and `singguard._EXPLANATION_MAX`,
  the old name of `EXPLANATION_MAX` (argus-cortex#415). They stayed for curator releases before 0.28.0, all of which
  pin cortex below this version. **Migration:** import the same names from `moderation.transport`; `_request_json` is
  `request_json` there.

### Added

- **`net.is_self_hosted_host(host)`** says whether a host, as written, is a non-global address or a local name
  (`localhost`, a bare name, `.local`, `.lan`, `.internal`, `.home.arpa`). A percent-encoded or Unicode name is
  refused, because a client may decode it to another host; write it in its `xn--` form. So is a number too large for an
  address, which a client may wrap to a public one.
- **`argus_cortex.worker.SerialWorker`** runs a service's jobs one at a time on one thread that retires when idle, and
  says which job ids are still live, so a record a restart left at "running" can be told apart. argus-mint has three
  copies of it.
- **`parse_iso`** (`argus_cortex.timestamps`) reads an ISO timestamp, a `datetime` or a `date` as an aware UTC
  `datetime`, a value without an offset as UTC, and answers `None` for anything that is no timestamp.
- **`argus_cortex.jsonl`**: `read_jsonl(path)` and `jsonl_rows(lines)` read a JSON Lines log, skipping a line that is
  cut short, malformed or not an object. A missing file has no rows; any other `OSError` is raised.
- **`embeddings.unit_vector` and `embeddings.cosine_distance`** scale a vector to unit length, and give the cosine
  distance of two (0 to 2, rounded to four places). Vectors of different lengths are a `ValueError`.
- **`settings.env_flag`, `settings.TRUTHY` and `settings.FALSY`**: moved from `argus_cortex.server`, so reading a flag
  no longer needs Starlette. Importing them from `server` still works.

### Changed

- `moderation.transport.request_json` (and `post_json`, `get_json`) refuses a JSON body larger than `JSON_MAX_BYTES`
  (1 MiB) instead of reading without a cap.
- `limits.open_audio` refuses a `max_seconds` that is not finite, not a number or too large with `ValueError`.
- `pose_wire.PoseSetComparison` refuses a `close_excess` that isn't `max(0, close_share - baseline_close_share)`.
  argus-puppet has always computed it that way.
- `net.fetch` caps the encoded bytes it keeps for a `Content-Encoding: deflate` body at `max_bytes`, as it caps the
  decoded ones: a zlib header followed by endless empty blocks produced no output, so nothing refused it and the
  buffer grew with whatever the server sent.
- **argus-iris is now vramstoker** (its ADR-0033). `SUITE.md`, the consumer check and the docs name it so; the repo
  moved to `smk762/vramstoker`, where the old address redirects. Nothing in the package changes: the lease contract,
  `ARGUS_GPU_BROKER_URL`, `ARGUS_GPU_BROKER_TOKEN` and the wire schemas are as they were (one schema description names
  the broker). `brand/packages/vramstoker` has its marks, lockups and favicons, without the `argus-` prefix;
  `brand/packages/iris` stays until the sites that use it have moved. `suite_links` still says iris until vramstoker has
  a PyPI release.

### Fixed

- **GPU lease:** a lock file unlinked just as a waiter opened it was refused as having "other hard links". The
  waiter now reopens the path, as it does when the file is replaced later in the wait.
- An async GPU broker lease that re-attaches under a new id while the caller is cancelled twice still releases the
  new id. A cancelled `alease` waiter releases the lock even if the event loop closes before the done callback.
- `gpu.Footprint` stores `kind` stripped, as it was already validated.
- `settings`: a suite file replaced while it was being read could be cached under the old file's identity, or the old
  values under the new one's, until the next change. What is cached now always belongs to the file that was read.
- `python -m argus_cortex.settings` says when it can't list the suite file's directory, instead of skipping the check
  for other files there in silence.
- `net.fetch` refuses a malformed URL (`http://[::1/`) with `UrlRefused` instead of a bare `ValueError`, and accepts
  `Content-Encoding: deflate` as a raw RFC 1951 stream as well as a zlib wrapper.
- `net.is_loopback_host` ignores a trailing dot (`localhost.`, `[::1].`).
- `peers`: an `ImportError` raised while reading a directory's reply is no longer reported as httpx being missing, and
  `repr(Peer)` no longer raises on a malformed URL.
- `moderation.transport.service_url` matches whole path segments, so a base of `/recheck` with path `/check` becomes
  `/recheck/check`. `multipart_image` sanitizes the field name the same way as the filename.
- `fs.extract_tar` refuses a stored symlink target whose `..` follows an in-tree symlink (`sub -> .` then
  `sub/../…`), which `posixpath.normpath` treated as staying inside the tree.

### Development

- **Consumer check:** a PR that changes cortex runs every consumer's own tests on cortex before and after it, and fails
  on what it newly breaks ([ADR-0017](docs/adr/0017-run-every-consumers-tests-on-a-cortex-change.md)). It matches
  cortex extras case-insensitively (PEP 503) and bounds `uv venv` and `uv pip install`.
- CI checks the branch rules: a PR into `main` must come from `dev`, and `main`'s tree must match its merge base
  with `dev` (`scripts/check_branch_rules.py`, `.github/workflows/branch-rules.yml`). The workflow runs `dev`'s copy of
  the script, so a PR that edits the script is still judged by dev's. A PR can still edit the workflow file itself, so
  the jobs must also be required status checks in the branch ruleset.
- CI calls argus-ci v1.5.0 and runs the tests in four processes (`test-workers: 4`), so a PR waits less for them.

## [0.23.0] - 2026-12-20

**Upgrading, in short:** Python 3.12 or newer is required. The new helpers are opt-in, but four existing calls now
refuse or raise where they did not (under Changed): the GPU lock file, its temp-directory default, `gpu.Footprint`,
and `fs.fsync_dir` with `fs.write_atomic`.

### Added

- **`server.env_flag` and `settings.get_int` take a declared `Setting`**, as `api_token` and `bearer` already do, so
  a service renaming a flag or a number to `ARGUS_<SERVICE>_<NAME>` still reads the old name (argus-cortex#409).
  Without this, a protection flag left under its old name would have read as off.
- **`argus_cortex.moderation.transport`** is the HTTP path the moderation clients share, now public so a service with
  its own detector client imports it instead of reaching into `moderation._http` (argus-curator does, in four modules):
  `service_url`, `sibling_url`, `multipart_image`, `post_json`, `get_json`, `request_json`, `is_number`, and
  `unreachable(url, timeout)`, new: why a server can't be used, or `None` when it answers anything below 500.
  `moderation.singguard.EXPLANATION_MAX`, the length a guard's explanation is cut to, is public too. The old private
  names still work for released curators.
- **`server.BodyCap(app, max_bytes=None, path_caps=, methods=, error_key=, what=)`** caps the size of a request body
  without buffering it (ai-code-auditor#771). A declared `Content-Length` over the cap is a `413` before anything is
  read, a malformed or conflicting one is a `400`, and a chunked body is counted as it arrives. `path_caps` sets a
  cap per exact path, matched with or without the app's `root_path`. A handler that catches `ValueError` around its
  body read must re-raise `limits.TooLarge`.
- **`limits.read_file_capped(source, max_bytes)`** reads a local file or binary stream up to a cap, and
  **`limits.read_member(archive, member, max_bytes, strict_size=False)`** does the same for one member of a zip or
  tar, counting the bytes it really unpacks to (ai-code-auditor#771). Over the cap is `TooLarge`; a missing,
  non-regular, corrupt or unsupported member is `BadInput`.
- **`server.HostGuard(app, trusted_hosts=())`** refuses every HTTP request, reads included, whose `Host` is not an
  IP literal, `localhost`, or a name in *trusted_hosts* (argus-cortex#381). The same list and host parsing as
  `cross_site_refuse`. Shorthand IPv4 (`127.1`, `0x7f.0.0.1`) counts as an address; trailing DNS dots are
  stripped. A caller that reaches the service by a DNS name lists that name. **Migration:** adopting it is a
  breaking change for operators whose clients use a DNS name that is not yet listed.
- **`fs.extract_tar(tar, dest, drop_escaping_links=False)`** unpacks an archive with nothing landing outside `dest`
  (ai-code-auditor#771, ported from ai-code-auditor). It checks links again after tarfile's `data` filter, which let
  some through on CPython 3.13.5, raises only `tarfile.TarError` for a refused archive, and leaves `dest` as it was.
- **`net.open_peer(request, timeout=, follow=())`** is `urlopen` for a URL the operator configured
  (ai-code-auditor#771): http(s) only, no environment proxy, every redirect refused unless `follow` names its target
  (`net.SAME_ORIGIN` or an `allow_hosts` entry). For the hand-written openers and redirect handlers across the suite.
- **`limits.read_response(resp, max_bytes, deadline=None)`** reads a `urllib` answer under a size cap and, if given, a
  total deadline (ai-code-auditor#771, from argus-darkroom's `read_capped`). Over the cap is `TooLarge`.
- **`clamp01(x, *, pass_non_finite=False)`** maps NaN to `0.0` and clamps `±inf` to the nearer end of `[0, 1]`
  (`+inf` is `1.0`, `-inf` is `0.0`). Pass `pass_non_finite=True` to return NaN and `±inf` unchanged, for a
  caller whose own `[0, 1]` check should refuse a score that could not be measured rather than rank it
  (argus-proof's scorers).
- **`fs.write_atomic(..., tmp_prefix=)`** names the temporary file `<tmp_prefix><random>.tmp` in place of
  `.<name>.<random>.tmp`, for a caller that sweeps what a crash left by its own pattern (argus-darkroom's
  `<id>.*.tmp`). A prefix with a path separator or NUL raises `ValueError`.

### Fixed

- **`fs.extract_tar` across filesystems** lands each member at the same path as a same-filesystem rename.
  The `EXDEV` fallback no longer nests a directory inside an existing destination directory
  (`shutil.move`'s rule), so a caller that later reads `dest` finds the moved content.
- **`fs.extract_tar`'s `EXDEV` fallback** keeps `rename` semantics for a move onto the same path
  (a no-op) and refuses a directory moved into its own subtree (`EINVAL`), instead of deleting the
  source or recursing until the path limit.
- A broker restart that accepts the re-POST and then drops the response no longer cancels the forgotten lease id
  and leaves the new one queued. The new id is cancelled, sync and async.
- `pose_wire.PoseSetStats` refuses a nonzero `diversity` or `mean_pairwise_distance` when fewer than 2 poses are
  usable or no pair is comparable, as those fields' descriptions already require.
- SingGuard downscale treats a multi-picture JPEG (MPO, including an Ultra HDR gain map or an embedded
  preview) as one picture: it judges the primary frame and re-encodes it. Animated GIF/WebP/APNG and
  multi-page TIFF are still refused. A palette-and-alpha image (mode PA) is converted to RGBA before the
  PNG encode, so a large one can be shrunk instead of being rejected.
- A suite settings file that exists but cannot be checked (a permission error, say) now means no settings, with a
  warning. The next candidate file used to be read in its place. `settings.suite_file()` and
  `python -m argus_cortex.settings` name that file too. A same-size rewrite that puts the modified time back is now
  noticed.
- `hashing.sha256_cached` returns the digest, uncached, when the file is removed just after it was read, instead of
  raising.
- `gpu.describe_holder` skips a timestamp it cannot turn into a duration. A huge integer in the lock-file
  record no longer raises out of a timeout.
- `PoseAdherence` refuses a verdict whose matches do not fit `output_people`: `matched` cannot exceed it,
  and each matched output index is distinct and in range.
- `tracing.setup` returns `False` and starts nothing when a real tracer provider is already set.
- `net.plaintext_credential_host` and URL checks keep an explicit port `0` instead of treating it as the
  scheme default.
- A GPU holder record stays within the bytes a waiter reads after JSON escaping, including a non-ASCII
  caller. The lock page says a crash can leave that record stale.
- Peer and suite-file "say once" warnings take the module lock, so two threads do not both log the same
  first warning.
- `net.fetch` and `net.afetch` decode every member of a multi-member gzip body, where they used to
  return the first one as the whole. Other data after the end of a compressed body is now refused; the zero
  padding that may follow a gzip member is still skipped.
- A redirect to port `0` no longer counts as the same origin as the scheme's default port in `backends` and
  `moderation`, so it carries no credentials.
- `pose_wire.PoseResult` refuses `people` that are not ordered largest first by box area, and `PoseSetStats`
  refuses a `comparable_share` or `largest_cluster_share` that disagrees with its counts.

### Changed

- `request_json` refuses a header with a line break as a `ModerationConfigError`, as `post_json` already did. Before,
  it reached `http.client`, whose `ValueError` read as "a body that is not JSON".
- **Python 3.12 is the floor** (`requires-python = ">=3.12"`, was `>=3.11`). CI tests 3.12 and 3.13, and the
  release install check covers both. **Migration:** a virtualenv on 3.11 has to be made again. Ship this as a
  minor release: a package that caps cortex below the next minor keeps the old floor until it raises its own
  (argus-cortex#387).
- **`fs.fsync_dir`, and so `fs.write_atomic`, raises a real directory fsync failure** (`EIO`, `EACCES`, a missing
  directory) instead of ignoring it. Only "this platform or filesystem can't" is still a no-op. When `write_atomic`
  raises for this, the file has already been replaced; pass `dir_fsync=False` for a directory the process can write
  but not read.
- **The GPU lease refuses a lock file other users can open** (any other-access mode bit left after its own `chmod`)
  with a `RuntimeError`. **Migration:** delete a `0666` lock file that an older cortex made under another user.
- **The temp-directory GPU lock moved** from `<tempdir>/argus-gpu-<uid>.lock` to
  `<tempdir>/argus-gpu-<uid>/argus-gpu.lock`, in a `0700` directory. A default outside `/run/argus-gpu` is logged once.
  **Migration:** a host that relies on this fallback upgrades its GPU services together, since the old and new paths
  don't exclude each other.
- **`gpu.Footprint` refuses a `model_mb` larger than its `vram_mb`** with a `ValueError`.
- `suite_links`: argus-retina and ai-code-auditor name their live demos (retina.dragonhound.dev,
  auditor.dragonhound.dev), and argus-forge names Studio's Forge page (studio.dragonhound.dev/forge/) as its demo.
  No `best` link changes: each of the three still resolves to its docs page.

- `SUITE.md`: argus-echo 0.4.0, row unchanged. Echo moves to cortex 0.21: its GPU engines gate `/admin/*` with
  `auth.admin_bearer` and leave the plain-http broker rule to the broker client. On its Grok engine,
  `POST /synthesise` and `/synthesise/stream` need a named consumer's `ECHO_CLONE_TOKENS` bearer, as the clone
  routes do on every engine (xAI bills each utterance); a consumer that speaks through Grok sends its token.

## [0.22.0] - 2026-12-14

**Upgrading, in short:** `ARGUS_ADMIN_OPEN` is no longer read. A dev setup that still sets it gets `503` on
`admin_bearer` routes until it sets `ARGUS_ADMIN_INSECURE=1` instead (the 503 says so).

### Removed

- **`ARGUS_ADMIN_OPEN`**, the old name of `admin_bearer`'s dev opt-out, as 0.21.0 announced. Set on its own, it now
  leaves the route closed, so a setup that missed the rename fails closed instead of open.

### Added

- **`wire.version_check(field_name, supported_majors, label=, error=)`**: the validator `make_versioned_base` puts on
  its base, for writing a versioned base as a class. A type checker can't read a class built at runtime, so mypy
  rejects every subclass of a `make_versioned_base` base; a class with the field and `version_check` in its body
  behaves the same and type-checks (example in its docstring). `make_versioned_base` is unchanged and now uses it.

### Changed

- The versioned bases in `gpu_wire`, `pose_wire` and `service` are written as classes with `version_check`. Their
  names, fields, validators and every committed schema are unchanged (iris's and puppet's contracts included).
- `settings.get(name, default)` with a `str` default is typed as returning `str`, not `str | None`, so a caller
  that type-checks can drop its own `None` handling. Behaviour is unchanged.
- All of `src/` passes mypy, with typing-only fixes and no baseline left: a `TypedDict` for `gpu_broker`'s lease
  options, `POSE_LAYOUT` is `Final` (typed as its `Layout` literal), `moderation._http.is_number` is a `TypeGuard`,
  and `gpu_wire`'s duplicate-name check reads `kind` or `name` by type rather than `getattr`.
- CI: argus-ci's workflows are pinned to v1.2.0 (from v1.0.0), so cortex runs the suite rules added since,
  `admin-fail-open` among them. Its type check is on (mypy 2.4.1, `[tool.mypy]` in `pyproject.toml`), and its
  coverage floor is 95% (95.6% today).

## [0.21.0] - 2026-12-13

**Upgrading, in short** (details under each entry below):

- **GPU lock:** a world-writable lock directory (the old `/tmp/argus-gpu` at `1777`) is refused. Finish the move to
  `/run/argus-gpu` (ADR-0014), or set `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR=1` while you do.
- **Flags:** `server.env_flag` raises `ValueError` on a set but unrecognised value instead of reading it as off.
- **Admin routes:** move hand-written admin checks to `auth.admin_bearer`, and rename `ARGUS_ADMIN_OPEN` to
  `ARGUS_ADMIN_INSECURE` before 0.22.0.

### Added

- **`auth.admin_bearer(listen_host=...)`: admin routes with the suite's one dev opt-out** (ai-code-auditor#771).
  `bearer`, closed while the token is unset, unless `ARGUS_ADMIN_INSECURE` is exactly `1`, the server listens on
  loopback and `ARGUS_PUBLISHED_BIND` is set and loopback, all read per request. A set token always wins. The 503
  says what is missing. It replaces the hand-written admin checks in agent-composer, argus-echo, argus-retina, voluptas,
  argus-iris and argus-mask, and is at least as strict as each
  of them (`tests/test_auth_admin_oracle.py`). `admin_insecure_refusal`, `ADMIN_INSECURE` and `PUBLISHED_BIND` are
  public too. `bearer(open_when_unset=...)` is unchanged and stays public. Migration: `docs/paved-roads.md` section 3.
- **File hashes: `sha256_file` and `sha256_cached`** (on `argus_cortex.hashing`, re-exported from `argus_cortex`), for
  the copies in atlas, darkroom, proof, mask and survey. `sha256_file` streams a file in 1 MiB chunks and caches
  nothing. `sha256_cached` memoizes for the process by resolved path and stat fingerprint (device, inode, size, mtime,
  ctime), keeps at most `CACHE_MAX` (256) paths, least recently used first out, and never caches a file that changed
  while it was read. `clear_cache()` empties it.
- **Crash-safe writes: `fs.write_atomic` and `fs.fsync_dir`.** `write_atomic` writes to a temporary file in the same
  directory, fsyncs it, `os.replace`s it into place and fsyncs the directory; on any failure the target keeps its old
  bytes. The file mode is `mode=`, the existing file's with `preserve_mode=True`, otherwise `0o600`. `fsync_dir` is a
  no-op where a directory can't be fsynced. `xmp` writes its sidecars through them, with the same modes as before.
- **`fs.is_safe_name`**: whether a value passes `safe_name`, as a boolean that never raises.
- **GPU lease helpers on `argus_cortex.gpu`**, for the copies in atlas, proof, darkroom, forge and mint: `Footprint`
  (a work kind, optional target, `vram_mb`, `model_mb`, `preemptible`, validated on construction), `LEASE_ERRORS`
  (refused, timed out, broker unusable) and `lease_failure(exc)`, the message to record for each. `BrokerError` is
  re-exported from `gpu`; httpx stays behind `[remote]`.

### Deprecated

- **`ARGUS_ADMIN_OPEN`**, the opt-out's other name, is read by `admin_bearer` while `ARGUS_ADMIN_INSECURE` is unset,
  with a warning logged once. Rename it; it is dropped in 0.22.0.

### Changed

- `SUITE.md`: argus-lens 0.19.0, row unchanged. The "Caption or keyword images" row names
  `/immich/caption/stream` too: lens captions an Immich album or library, writes descriptions back, keeps one a
  person wrote unless asked (`write_back_mode`), and reads Immich 3 albums. Its write routes take
  `ARGUS_LENS_API_TOKEN` on every bind address, stricter than ADR-0012.
- `server.env_flag` refuses a set-but-unrecognised value (`ARGUS_PROOF_READ_ONLY=enabled`) with `ValueError`.
  It used to warn and return off, which left a protection flag disabled on a typo. Unset and `0`/`false`/`no`/`off`
  are still off.
- `SUITE.md`: a row for argus-squire, the suite's acting agent (scaffolded, no release yet), so its `suite` check
  finds it. No port is assigned yet.
- `SUITE.md`: argus-proof 0.9.0, row unchanged. Proof reads puppet's comparison through `pose_wire`, records
  cortex's content rating per image, refuses cross-site browser writes (`cross_site_refuse`), and its `-score` image
  scores identity on CUDA.
- `SUITE.md`: argus-mint 0.4.0. A teaser can name a reviewed pose (argus-puppet keypoints), which darkroom paints the
  figure in; mint sends lens, curator and forge their `ARGUS_<PEER>_API_TOKEN` through `peers.peer_auth_headers`.
- `SUITE.md`: argus-mask 0.5.0. Voices come from every configured echo engine (Grok included); mask sends curator
  its `ARGUS_CURATOR_API_TOKEN` through `peers.peer_auth_headers`, and echo its own clone token on the clone routes.
- Package metadata: PyPI keywords and Trove `Topic ::` classifiers, so PyPI lists the package under its subject.
- `SUITE.md` fits its 16,000-byte budget again (it was 16,062): "Local checkouts" drops a sentence that repeated the
  `sibling-checkout-read` rule.
- `SUITE.md` "Need it? Use it" names this release's helpers (`fs.write_atomic`, `fs.is_safe_name`, `sha256_file`,
  `sha256_cached`, `gpu.Footprint`, `gpu.lease_failure`) and is pruned to 15,665 bytes: the echo, mask and
  resident-model pairs are one row each, and detail a repo row or README already carries is gone.

### Fixed

- **A world-writable GPU lock directory is refused** (the old `/tmp/argus-gpu` at `1777`, or a world-writable temp
  dir): any local user could create the lock first and hold it forever. Set `ARGUS_GPU_ALLOW_OPEN_LOCK_DIR=1` only
  during cutover to `/run/argus-gpu`; that path still logs one warning per coordinator. ADR-0014 and `docs/gpu.md`
  say so.

## [0.20.0] - 2026-12-09

**Upgrading, in short** (details under each entry below):

- **Suite file:** a root-owned file must be `root:argus` mode `640`; `0444`, or a root-owned file in another group, is
  no longer read. `/etc/argus` should hold only `suite.env` (a warning names anything else), and `suite.env` only what
  every argus container may read (ADR-0011, ADR-0013).
- **GPU lock:** on each GPU host add `d /run/argus-gpu 3770 root argus -` to tmpfiles.d, then move every GPU service's
  lock mount from `/tmp/argus-gpu` to `/run/argus-gpu` at once (ADR-0014). `python -m argus_cortex.settings
  --container` prints the steps.
- **Credentials over plain http:** the broker token, admin token, `RemoteBackend` keys and moderation Basic auth are
  dropped for a plain `http://` host that is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`; list such a host,
  or use https.
- **Images:** the 0.14.0 `open_image` fix is withdrawn. `max_pixels` above Pillow's own limit is no longer honoured;
  an image over about 179M pixels is `TooLarge` whatever `max_pixels` says.
- **For services:** bind `server.DEFAULT_BIND` and gate write routes with `server.api_token` (ADR-0012); callers send
  `peers.peer_auth_headers`. `allow_hosts` takes `scheme://host:port` to pin the scheme too.

### Changed

- **`/etc/argus` holds only `suite.env`, and `suite.env` only what every argus container may read**
  ([ADR-0013](docs/adr/0013-etc-argus-holds-only-what-every-argus-container-may-read.md), #297, #308). Every
  container that mounts the directory can read every file in it and every value in the suite file, `HF_TOKEN`
  included: use a fine-grained, read-only HF token, and keep a secret one service needs in that service's own
  environment. No compose change. `settings` now logs one warning per process, the first time it reads
  `/etc/argus/suite.env`, naming every other entry in that directory (hidden and temporary files included) by name
  only; a directory it cannot list is skipped and the file is still read. `python -m argus_cortex.settings
  --container` states the rule, and the default report names other entries beside the system file as `--as` does.
- **The host GPU lock moves to `/run/argus-gpu`, `root:argus` mode `3770`, and the lock file is `0660`** (#294,
  [ADR-0014](docs/adr/0014-gpu-lock-in-a-group-directory-observed-with-a-soft-cap.md)). The lease opened it `0666`
  so any local user could hold the lock (a host-wide GPU stall) or replace it; it now makes it `0660` (narrowing a
  file an older cortex made `0666`) and relies on the setgid directory for group `argus`. `gpu.default_lock_path()`
  is in `/run/argus-gpu` when that directory exists, else `<tempdir>/argus-gpu.lock` as before. A lock directory every
  user can write to logs one warning per coordinator. New constants `gpu.LOCK_DIR`, `LOCK_DIR_MODE`, `LOCK_FILE_MODE`
  and `TMPFILES_LINE`; `python -m argus_cortex.settings --container` prints the host steps. The symlink and
  regular-file guards are unchanged. [`docs/gpu.md`](docs/gpu.md) is new.
  **Upgrading:** on each GPU host, add the tmpfiles.d line and create the directory
  (`echo 'd /run/argus-gpu 3770 root argus -' | sudo tee /etc/tmpfiles.d/argus-gpu.conf`, then
  `sudo systemd-tmpfiles --create /etc/tmpfiles.d/argus-gpu.conf`); change each GPU service's compose mount to
  `${ARGUS_GPU_LOCK_DIR:-/run/argus-gpu}:/run/argus-gpu` (or set `ARGUS_GPU_LOCK_DIR=/run/argus-gpu` in its `.env`),
  all services together, since they must share one file; restart them; then remove `/tmp/argus-gpu` and any
  tmpfiles.d line that made it. Services already need `group_add: ["8120"]`, which the suite file set up.
- `SUITE.md`: argus-retina 0.4.0 adds a "Need it? Use it" row for `X-Argus-Priority` on retina's `POST /infer`
  (waiting calls are served by class, `realtime` first; `/health`'s `queued` counts them).
- CI calls argus-ci at its `v1.0.0` release, pinned by commit SHA, instead of the moving `@v1` tag; Dependabot proposes each later argus-ci release as a PR.
- **`limits.open_image` no longer raises Pillow's process-wide `MAX_IMAGE_PIXELS`** for a `max_pixels` above twice
  it (about 179M): that window weakened the bomb check of every other `Image.open` in the process. Such a cap is
  now held to Pillow's limit, which withdraws the 0.14.0 fix that honoured a higher cap. **Upgrading:** an image
  over about 179M pixels is `TooLarge` whatever `max_pixels` says.

### Added
- **Bind loopback, gate write routes with a service token** ([ADR-0012](docs/adr/0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md),
  proposed), lifted from argus-lens#242 so forge, curator, lens and the rest stop hand-rolling it.
  `server.DEFAULT_BIND` (`127.0.0.1`); `server.api_token(env_var, *, open_without_token=False, exempt_paths=())`, one
  app-wide FastAPI dependency: reads and exempt route templates pass, anything else needs the bearer token (`401`),
  required on loopback too once set, and `503` when unset unless the service binds loopback and says so;
  `server.api_token_required()` for `/health`. `net.is_loopback_host()` (re-exported by `server`) is the one loopback
  check, shared with `plaintext_credential_host`. Callers: `peers.peer_token(name, *env)` reads their own names, then
  the suite-wide `ARGUS_<PEER>_API_TOKEN` (`peers.peer_token_env`); `peers.peer_auth_headers(name, url, *env)` sends
  it, never over plain http to a host that is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`. `auth.bearer()`
  also takes a declared `Setting`, so a renamed token keeps its old name as an alias.
- `net`: scheme-qualified `allow_hosts` entries (#302). `scheme://host:port` (or `scheme://host`, the port then the
  scheme's default) admits only that origin, so a redirect from an allow-listed `http://status.lan:9093/` to
  `https://status.lan:9093/` must pass the public-address rule. Plain `host` and `host:port` entries keep their
  meaning. A scheme entry is parsed strictly: an unknown scheme, a path (even `/`), userinfo or a bad port makes it
  match nothing. IPv6 hosts are bracketed. In `ARGUS_PLAIN_HTTP_KEY_HOSTS` only an `http://` entry can match.
- **Who holds the host GPU lock, and a soft cap on how long** (#296, ADR-0014). The holder writes a short record into
  the lock file (caller, pid, hostname, acquire time; never a secret) and clears it before letting go. A
  `GpuLeaseTimeout` from the lock wait, and its warning log line, now name the holder and how long it has held the
  lock (`held by lens-caption (pid 41 on 3f2a9c) for 412s ...`); an unreadable record is "an unknown holder", never an
  error. `ARGUS_GPU_LEASE_MAX_HOLD_S` (unset or `0`: no cap) makes the holder log one warning past the cap. Every
  `GpuLease` has `held_s` and `past_max_hold()` (and `max_hold_s`), so batch work can stop at a safe boundary; nothing
  is killed or taken away. `LeaseCoordinator` and `build_coordinator` take `max_hold_s`.
- `tracing` (experimental, the #241 spike): OpenTelemetry spans for `RemoteBackend` calls and GPU leases, and
  `model_call()` for a stage's own GenAI attributes and token counts. `setup(service)` exports over OTLP/HTTP to the
  endpoint in `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT` (read through `settings`); unset,
  nothing is traced. With tracing on, `gpu.coordinator_from_env()` returns a `TracedCoordinator` (the coordinator it
  would have returned is its `inner`). Spans carry metadata only: no full URL, body, prompt or subject name.
  `traceparent` goes only to servers the suite runs, never to a hosted provider. New `[otel]` extra.
- **Import contracts** (ai-code-auditor#57). `.importlinter` forbids cortex from importing an argus
  service package (`no-sibling-argus-packages`: a library imports no service) and keeps
  `argus_cortex.server` off the library modules (`entrypoints-on-top`). `make imports` runs them.
  CI calls argus-ci's `import-contracts.yml`, pinned by commit SHA at `v1.0.0` like the other argus-ci workflows
  (see "Changed"); no workflow here uses the moving `@v1` tag. NudeNet stays on the ruff `TID251` ban.
- **`argus_cortex.pose_wire`: argus-puppet's body-pose wire contract** (`puppet_version` 1.4), moved from
  argus-puppet's `models.py`, so curator, proof, lens, darkroom and mint validate puppet's replies with one
  set of models instead of five hand parsers (argus-puppet#1). The fields are puppet's 1.4 fields, none added,
  removed or renamed, which is why the version stays 1.4. The models and the committed `puppet-wire-schema.json`
  are stricter than the copy puppet commits at 1.4 (the `pose_wire` entries under "Fixed" list how): they refuse
  only documents the field docs already called impossible, which puppet does not produce, and argus-puppet
  regenerates its copy from this release. A reader validating against puppet's older 1.4 copy accepts everything
  this schema accepts. Pydantic only: the `(133, 3)` array helpers import numpy when called.

### Fixed
- **`pose_wire` refuses what its descriptions already ruled out.** An infinite or NaN threshold or distance in
  `PoseAdherence`, `AdherenceMatch`, `AdherenceRequest`, `PoseSetComparison`, `PoseMatch` and `CompareRequest` is
  refused (an infinite threshold made every person close, so `adheres` held for any pose). `PoseSetComparison`'s
  `output_nn_distance` is null exactly when `close_eligible` is 0, and `reference_nn_distance` exactly when
  `baseline_close_share` is null. From `puppet_version` 1.2, an unusable `PoseSetStats` item must name its
  `unusable_reason`. argus-puppet already produces payloads that pass. No field was added, removed or renamed.
  The committed schema is stricter where the other `pose_wire` notes say so (a score bound of [0, 1], path
  `pattern`s, `oneOf`). That is a reviewed exception to the schema-compat rule: those documents are ones the field
  docs already called impossible, `puppet_version` stays 1.4, and no earlier cortex tag shipped this schema.
- `net.plaintext_credential_host` takes `::ffff:127.0.0.1` (a local IPv4 client on a dual-stack listener) for
  loopback on Python 3.11 and 3.12 too.
- A health check's `detail` drops the whole URL userinfo, up to the authority's last `@`, so a password holding an
  unescaped `@` no longer leaves its tail in `/health`.
- A GPU lease TTL of NaN, zero, a negative number or `-inf` heartbeats every `MIN_BEAT_S`, not every `MAX_BEAT_S`
  (NaN used to give the slowest beat).
- `settings.apply("NAME")` with one name as a string sets that name only, not every suite variable whose name is a
  substring of it.
- Moderation clients: a URL with empty userinfo (`http://@host/`, `http://:@host/`) sends no `Authorization`
  header, and a header *name* with a line break is refused as `ModerationConfigError` like a value.
- `python -m argus_cortex.settings --as` names any other file beside the suite file (every container that mounts
  `/etc/argus` can read it), and `--container` says to keep only `suite.env` there.
- The release waits for the new wheel on the PyPI index by its literal name (`grep -F`); as a regex its dots matched
  any character.
- **A cancel that lands while a GPU lease or registration is being left is no longer swallowed.**
  `BrokerCoordinator.alease` and `aregistered` cancel their background task and wait for it; a cancel aimed at the
  caller during that wait (shutdown, a client disconnect) was taken for the task's own and dropped, so the caller
  ran on. It is now raised once the lease is released.
- **A peak VRAM the wire refuses no longer stops a heartbeat or a release.** `GpuLease.peak_vram_mb` is a plain
  attribute a caller can set to anything; a negative or non-integer value raised while building the body, so the
  beat was lost or the lease stayed held until its TTL. The peak is dropped and the request goes out.
- **`RemoteBackend` makes one HTTP client under concurrent first calls.** Its methods run under
  `asyncio.to_thread`: two threads each created a client and one was never closed, and an `unload()` at the wrong
  moment handed a caller `None`. Creation and `unload()` now share a lock.
- **Moderation clients keep credentials on the origin they were configured for.** urllib copied the URL's Basic
  auth and a caller's headers onto a redirected request wherever it went. A redirect to another scheme, host or
  port now carries no request headers, and one from `https` down to `http` is refused (a failed check).
- **`settings.apply()` refuses more variables**, in any letter case: `NODE_OPTIONS`, `NODE_PATH`,
  `JAVA_TOOL_OPTIONS`, `JDK_JAVA_OPTIONS`, `_JAVA_OPTIONS`, `PERL5OPT`, `PERL5LIB`, `RUBYOPT`, `RUBYLIB`, `GIT_*`,
  `BASH_FUNC_*` (they start code in a child process), and `HTTP_PROXY`, `HTTPS_PROXY`, `FTP_PROXY`, `ALL_PROXY`,
  `NO_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` (they redirect or re-trust
  its HTTPS). **Upgrading:** a proxy or CA bundle set in the suite file is no longer copied into the environment
  by `apply()`; set it in the service's own environment. `settings.get` still reads it.
- **A relative `XDG_CONFIG_HOME` is ignored**, as the XDG spec says: it named a suite file under the directory the
  process was started in. The home `.config` is used instead.
- **`settings.suite_settings()` returns a read-only mapping**: callers share the cached one, so a caller that
  changed it changed the settings for every other. Its docstring now says what the code always did: a refused
  suite file gives no settings, and a later candidate is not read in its place.
- **`puppet-wire-schema.json` bounds a keypoint's score to [0, 1]**, as the models always have: a reader validating
  with the schema alone accepted 1.5. Same `puppet_version` 1.4, for the reason given under "Added". The file was not
  in any earlier cortex tag (`v0.20.0` is the first that ships it, already with this bound), so
  `test_schema_compat` had no prior tagged copy to compare and correctly did not flag the tighten.
- **A re-run of the release workflow reaches the GitHub Release and the stage dispatch**: both PyPI uploads skip
  files already there instead of failing, which had skipped every job gated on the upload.
- **Tests.** `test_suite_map` finds a section by its whole heading (not a prefix), counts a `type X = ...` alias
  and a walrus in a lambda's default, and no longer counts a bare `x: int`; the pose_wire `oneOf` helper raises
  rather than asserts; `test_schema_compat`'s `release_version` is named for what it does (the first version
  heading, whatever its date); peer discovery's redirect case has a test named for it.
- `INVARIANTS.md`: the GPU broker row says outright that the client falls back.
- **A suite file other users can read is refused, root-owned too** ([ADR-0011](docs/adr/0011-refuse-a-suite-file-other-users-can-read-root-owned-too.md),
  superseding the rule half of ADR-0009): a root-owned `0444` file put the broker token, admin token and store
  credentials in reach of every local account. Only a root-owned file may be group-readable (`root:argus` 640).
  **Upgrading:** a root-owned `0444` suite file is no longer read; `chown root:argus` it and `chmod 640`.
- **A suite-file line whose value holds a NUL sets nothing**: it is still reported bad, and an earlier line for the
  same name stays in force, so a corrupted `GUARD=...` no longer replaces a valid one with a value read as off.
- **A root-owned, group-readable suite file must belong to group `argus`** (gid 8120, or the host's `argus` group;
  ADR-0011's layout): a `root:users` or `root:adm` 640 file handed its secrets to every member of that group.
  **Upgrading:** a root-owned 640 suite file in any other group is no longer read; `chown root:argus` it.
- **A suite file's lines end only at `\n`, `\r\n` or `\r`**: a form feed, `\x85`, U+2028 or U+2029 in a value no longer
  cuts it short or shifts the line numbers a warning reports.
- **Moderation clients no longer send a URL's `user:password@` over plain `http://` to a host nobody allowed**, the
  rule `RemoteBackend` and the broker client follow: to a host neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`
  the Basic auth header is dropped, with one warning per host naming the variable. **Upgrading:** a NudeNet,
  SingGuard or OCR server on a LAN host behind Basic auth needs that host in `ARGUS_PLAIN_HTTP_KEY_HOSTS`, or https.
- **A hung sync health check holds one worker thread, not one per refresh.** A timeout cannot stop a thread, so each
  refresh after the TTL took another from the loop's default executor until `to_thread` stalled service-wide. While
  the last call still blocks, a refresh now reports `timeout` at once.
- **`pose_wire.PoseAdherence` agrees with itself**: `close <= matched <= comparable <= target_people`, one match per
  target person, `adheres` exactly when at least one target person is comparable and every one is close, `distance`
  and `mean_distance` null exactly when nothing matched, and each match's `close` and `mirrored` agree with its
  distances against `threshold`. An `AdherenceMatch` with an `unusable_reason` has no matched output. The committed
  schema states `PoseSetSource`'s (and `StatsRequest`'s) "exactly one of `results` or `path`" as a `oneOf`, so
  argus-puppet regenerates its committed copy when it moves to this release.
- **Tests.** `test_schema_compat` finds `*_version` fields inside inline objects, `items`, `anyOf` and draft-07
  `definitions`, and catches one removed in a patch release; `test_suite_map` counts only real bindings
  (`obj.attr = 1` defines nothing) and fails on a table without its separator.
- **`pose_wire.PoseAdherence.distance` and `mean_distance` must be the largest and the mean of the matched
  distances**, not only null exactly when nothing matched (argus-puppet already computes them so).
- **A GPU lease heartbeat survives any `ttl_s` the broker answers.** The interval, a third of the TTL, is kept within
  0.5 s to 20 min (`MIN_BEAT_S`, `MAX_BEAT_S`): `ttl_s: Infinity` raised in `Event.wait` and ended the heartbeat
  thread, so the broker expired a lease still in use, and a tiny one posted heartbeats in a busy loop.
- **`BrokerCoordinator.unregister()` is True on a 404**: the broker had already forgotten the tenant, which is what
  the goodbye asks. A 405 (a broker without the route) is still False.
- **`settings.parse_env` accepts any whitespace after `export`**, a tab included; `export\tFOO=1` was a bad line.
- **The release checks the wheel's version against the tag** before publishing: a tag that PEP 440 normalises
  (`v1.0.0-rc.1`) built another version, which PyPI took, and `dispatch-stages` then waited 10 minutes for a wheel
  that never came. The release workflow's actions are pinned by commit SHA, as CI's are.
- `SUITE.md`: the local checkout paths are for reading a sibling's docs, never a dependency (`sibling-checkout-read`),
  and an `argus-cortex` clone needs an `argus-core` link for the import block.
- **Tests.** `test_schema_compat` walks draft-07 tuple `items`, `prefixItems`, `not`, `if`/`then`/`else` and
  `dependentSchemas`; `test_suite_map` keeps a data row shaped like a separator and counts names bound by `except*`
  and `match`; the pose_wire `oneOf` helper skips an absent optional property and fails on what it cannot check.
- **Dependabot waits 7 days** after an action's release before proposing it (`cooldown`).
- **`pose_wire` refuses documents its own field docs call impossible.** A path field (`PoseResult.image`,
  `ImageOutcome.image`, `PoseLibraryEntry.source_image`, `ScanRequest.path`, `PoseSetSource.path`) with a leading `/`
  or `\`, a drive letter, a `..` segment or a NUL is refused, so no reader joins one outside its root (puppet already
  confines `path` with `safe_join`; this makes every reader do so). `PoseSetItem.cluster` and `xy` are set exactly
  when the item is usable; `DistanceQuantiles` must be finite and ordered (`p01 <= p10 <= p50 <= p90`);
  `AdherenceMatch` is never both `close` and `mirrored`, a `mirrored` match carries its `mirrored_distance`, and an
  unmatched one has none. argus-puppet already produces only documents that pass. No field was added, removed or
  renamed, so `puppet_version` stays 1.4, but the committed schema did change: the path fields gain a `pattern` and
  the two sources a `oneOf`, so it is stricter than the copy puppet commits at 1.4, which argus-puppet regenerates
  when it moves to this release. Nothing here was in a cortex release before, so there is no earlier cortex schema
  for `test_schema_compat` to break.
- **A GPU lease request whose first POST is lost twice is cancelled**, not left queued at the broker. `request_id`
  makes a third, non-waiting POST answer with the lease the broker queued, which is then released `cancelled` before
  the caller falls back; before, the broker could grant it later and hold VRAM until its TTL ran out.
- **`RemoteBackend` without a configured `base_url` can call the URL a lease names** (`base_url=` per call); a call
  with neither still raises `BackendError`. A configured `base_url` with a bad port (`:abc`, `:99999`) raises a
  `BackendError` naming the port problem instead of a bare `ValueError`.
- **Only `localhost` itself counts as loopback for the plain-http key check**, not every `*.localhost` name: nothing
  is resolved there, and not every resolver keeps those names on loopback. **Upgrading:** a `http://<name>.localhost`
  endpoint that takes a key needs `<name>.localhost` in `ARGUS_PLAIN_HTTP_KEY_HOSTS`.
- **Tests.** `test_schema_compat` refuses a wire `*_version` that moves in a patch release (0.16.1 moved
  `service_version` to 1.1, which readers on 0.16.0 refuse); `test_suite_map` checks every table row, not only
  rows that already start `| **`, and resolves names bound inside module-level `if`/`try`/`with`/`for` blocks.
- **The GPU broker client and peer discovery no longer send tokens over plain `http://` to a host nobody allowed**
  (#289), the rule #287 gave `RemoteBackend`. With an `http://` `ARGUS_GPU_BROKER_URL` whose host is neither
  loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`: a broker token is never sent and the broker counts as unreachable,
  so leases come from `ARGUS_GPU_BROKER_FALLBACK`; without a broker token, registrations go without the service's
  admin token (`X-Argus-Admin-Token`, which opens its `/admin/*` routes), so the broker can't unload its models; and
  peer discovery is off. Each says so once in a warning naming the variable, never a token. The shared check is
  `net.plaintext_credential_host` (with `net.PLAIN_HTTP_KEY_HOSTS_VAR`). **Upgrading:** a broker on plain http needs
  `ARGUS_PLAIN_HTTP_KEY_HOSTS=<GPU_HOST>:8120` in the suite file, or iris served over https, before services bump.
- **`RemoteBackend` no longer sends its key over plain `http://` to a host nobody allowed** (#287). An `api_key`
  (or an `Authorization`, `Cookie` or `Proxy-Authorization` header) aimed at an `http://` URL whose host is not
  loopback is dropped, with a warning that names the host and the variable to set, never the key. **Upgrading:** a
  LAN model server that takes a key over plain http (a keyed Ollama or llama.cpp by IP) needs its `host` or
  `host:port` in the new suite-wide `ARGUS_PLAIN_HTTP_KEY_HOSTS` (comma-separated, read through `settings`, the same
  form as `net`'s allow-list), or it answers 401. `https://`, loopback and keyless hosts are unchanged.
- **A mistyped quote in the suite file no longer switches a setting off.** In 0.19.0 a bad line (an unclosed quote,
  or text after the closing quote) was skipped, so its variable read as unset; for a guard that turns on at any value
  it does not recognise, such as argus-forge's `ARGUS_FORGE_READONLY`, `ARGUS_FORGE_READONLY="true` meant read-only
  off. A bad line whose name is valid now sets that name to its whole value text, quotes included, and is still
  reported by line number. The caller sees a value it does not recognise: `env_flag` and `get_int` warn, a guard
  like forge's stays on, a token fails to match. A `Setting` default or example that would parse as a bad line is
  refused.
- **`FOO= # note` in the suite file leaves `FOO` blank.** It used to set `FOO` to `# note`: the value was stripped
  before the comment was split off, so the space that marks ` #` as a comment was gone. `FOO=#x` is still the
  literal `#x`.
- **An async GPU broker lease is released even if the task is cancelled again during the release.** A second cancel
  (a `wait_for` timeout, shutdown, or an anyio cancel scope, which cancels every await) abandoned the release POST,
  so the broker held the VRAM until the lease's TTL ran out. The release now finishes, bounded by
  `request_timeout_s`, before the cancel goes on; the same holds for giving up a queued request.

## [0.19.0] - 2026-12-04

### Added
- **Declared settings** (#209 section 5, [ADR-0010](docs/adr/0010-name-service-variables-argus-service-and-declare-them.md)):
  `settings.Setting` declares one variable a service reads (name, help, default or example, `secret`, `section`, and
  old names as `aliases`). `Setting.get()` tries the name and then each alias in the environment, then the same in
  the suite file, then the default, so the suite file never overrides a variable the process was given under any of
  its names; a value found under an old name logs a deprecation warning once, naming the
  variables and never the value. `service_env("lens", "CORS_ORIGINS")` gives the convention's name,
  `ARGUS_LENS_CORS_ORIGINS`. `render_env_example()` and `sync_env_example()` turn a service's list into its
  `.env.example`, every line commented out so a copy changes nothing, and
  `python -m argus_cortex.settings --env-example MODULE:ATTRIBUTE [--check]` writes it or fails CI when it is stale.
- **`utc_now()`**: the current time as an aware UTC `datetime`, beside `utc_now_iso()`, for code that compares or
  subtracts times. Replaces the `utcnow()` / `_now()` copies in iris, survey, forge, mask and scout.
- **`resident.ModelState`**: the resident contract's `model_state` as a `StrEnum` (`unloaded`, `loading`, `cpu`,
  `gpu`, `error`), held equal to `gpu_wire.ResidentState` by a test. Replaces the `TTSState` / `State` enums in
  argus-echo's engines and voluptas.
- **`clamp01()`** (`argus_cortex.numeric`): a score limited to `[0, 1]`, replacing the `_clamp01` copies in
  argus-echo's Miso, Qwen and XTTS servers and voluptas. NaN gives `0.0`; the copies gave `1.0`, so a reference clip
  whose SNR could not be measured ranked as the best one.
- **`settings.get_int(name, default)`**: an integer setting, read through the suite file like `get`. A value that is
  not an integer logs a warning naming the variable (never the value) and gives the default. Replaces the `_env_int`
  copies in argus-echo's Whisper server and agent-composer.

### Changed
- **Suite file quoting** (`settings.parse_env`). **Check your suite file when you upgrade.** A value that opens with a
  quote now ends at the matching quote, so `KEY="abc" # note` reads `abc` (0.18 kept the quotes and the comment).
  Anything after the closing quote but a ` #` comment, or no closing quote, makes the line bad. A bad line is skipped
  with a warning naming its line number, and its variable reads as unset (superseded in 0.20.0: a bad line
  whose name is valid now sets it to the whole value text). A value that holds its own quote character
  (`KEY="p"ss"word"`, which 0.18 read as `p"ss"word`) is now one of those: write it unquoted or in the other quote.
- **`fullmatch` codemod**: after `from m import *` no known pattern name is trusted, and `type NAME = ...` counts as
  a binding, as does a type parameter (`def f[PAT]()`).
- **ADR template** (#271): `docs/adr/0000-template.md` links ADR-0001 by absolute URL, worded as argus-pkg-template's
  copy (`See the suite's [ADR-0001](…)`). The relative link was dead in every repo that copied the template from here.

## [0.18.1] - 2026-12-01

### Added
- **`OcrClient.read(..., priority=)`** (#262): the caller's work class (`realtime`, `interactive`, `batch`,
  `background`), sent as `X-Argus-Priority` so a server that ranks by it can serve an interactive read before a batch
  one (retina's OCR server does not yet). Unset, no header is sent; any other value raises `ModerationConfigError`
  before the request. `post_json` refuses a header value with a line break the same way.

## [0.18.0] - 2026-12-01

### Added
- `RemoteBackend.post_json`, `post_bytes` and `get_json` take `base_url=`, a server for that call only, so a stage can
  call the node a GPU lease names: pass `lease.base_url` (`None` under the fallback coordinator means the configured
  URL) (#252). The URL must be absolute http(s) with a host, no credentials, query or fragment, or the call raises
  `BackendError` without echoing it. On another origin than the configured URL the client's `Authorization`,
  `Cookie` and `Proxy-Authorization` headers are not sent. There is no async variant: from async code, use
  `asyncio.to_thread`.
- `RemoteBackend.post_bytes(path, content, *, content_type)`: POST a raw body (an image, an audio clip) and read
  JSON, for providers that take the file as the request body (#255). Same retry rule and `BackendError` wrapping as
  `post_json`; `content_type` is required and sent per request, beside the client's headers.
- `embeddings`: a registry of the suite's embedding spaces, so a stored vector names the model that made it instead of
  a free-text model string (#251). `EMBEDDING_SPACES` holds `openai-clip-vit-l-14` (quarry, lens's caption
  embeddings), `openai-clip-vit-b-16` (lens's RAM++ packs, proof), `openai-clip-vit-b-32` (lens's eval metric) and
  `datacomp-xl-vit-l-14` (curator, under the name curator already uses), each with its Hugging Face repo, pinned
  revision, dimension, licence, inputs and normalisation. `embedding_space(name)` raises `UnknownEmbeddingSpace` for
  an unregistered name, `check_vector()` raises `EmbeddingMismatch` for the wrong length or norm, and `comparable()`
  compares two names. Stdlib only; it loads no model.
- `store.EMBEDDING_SPACE_FIELD` (`"embedding_space"`): the payload field a vector's space name goes in.

### Changed
- A `RemoteBackend` call that gets a 4xx/5xx raises `BackendError("<METHOD> <path> failed: HTTP <status>")`, without
  httpx's text naming the URL.

## [0.17.0] - 2026-11-29

### Added
- `moderation.rate_content`: the suite's one content rating, read off a NudeNet result: `explicit` when an exposed
  class reached NudeNet's 0.2 floor, else `suggestive` when a covered intimate class did (`SUGGESTIVE_LABELS`), else
  `safe`; `None` for an image nobody checked. With `ContentRating` and `CONTENT_RATINGS` (least to most). Moved from
  argus-curator unchanged, so a stage that needs a word for an image, not a score, uses the same rubric as curator's
  ratings and its `argus:ContentRating` XMP field.
- `suite_links`: every package's links (docs, PyPI, demo, GitHub) and the one to use, in that order (`link_for`,
  `PACKAGES`), committed as `suite-links.json` for non-Python readers such as dragonhound.dev. argus-echo, argus-iris and
  argus-herald link to their docs pages (smk762/argus-handbook#28, #29, #30), argus-retina has an entry, and
  ai-code-auditor links to its docs page (smk762/argus-handbook#35). The UIs and static sites (safelight, cull,
  lightbox, sightline, assay, realms, the handbook) link to their hosted demo.
- `docs/adr/`: architecture decision records in the MADR format, with a template, an index and ADR-0001 (the format).
  ADRs 0002 to 0008 backfill suite-wide decisions (shared code in cortex and HTTP between repos, the paved roads, the
  GPU lease contract, the `dev`/`main` branch model, argus-ci at `@v1`, the suite-rules baseline, dragonhound.dev as
  the only public copy of the docs), accepted by the decider on 2026-11-29 (#246). SUITE.md gains an "ADRs" section
  saying when a PR needs one (#235).
- `python -m argus_cortex.settings --container` prints how a host shares the suite file with its containers, and
  `--as UID[:GID,...]` says whether a container running as that user would read it. The setup is
  `/etc/argus/suite.env` owned by root, group `argus` (the fixed gid `settings.SUITE_GID`, 8120), mode 640, with the
  directory `/etc/argus` mounted read-only and `group_add: ["8120"]` in compose. One file then serves an image that
  runs as root, one that does not, and a host user in the group. What `settings` accepts is unchanged (ADR-0009, #218).

### Changed
- The suite-file docs no longer say to bind-mount your own file at `/etc/argus/suite.env`: a non-root image cannot
  open a host user's mode-600 file, and a root image refuses it as another user's. A refusal for either reason now
  points at `--container` (#218).
- `PEER_NAME_PATTERN` now lives in the stdlib-only `peer_names` module, so `service` no longer imports `peers`.
  `from argus_cortex.peers import PEER_NAME_PATTERN` still works.
- `gpu`: the lease contract (`GpuCoordinator`, `GpuLease`, `GpuLeaseTimeout`, `GpuLeaseRefused`, `NullCoordinator`,
  `DEFAULT_TIMEOUT_S`) moved to the new `gpu_lease` module, which `gpu` and `gpu_broker` both import, so the two no
  longer import each other. Every name still imports from `argus_cortex.gpu`; the classes' `__module__` is now
  `argus_cortex.gpu_lease`.

### Fixed
- `fs`: on Python 3.13 and later, `safe_join` and `is_within` accepted a path through a symlink loop (`loop`, `loop/x`,
  `loop/../link`). Such a path is refused on every version.
- `service.install_health`: a `capabilities` callable that raises, or returns an invalid value, no longer turns
  `/health` into a 500. The last good value is reported and a warning is logged once per run of failures.
- `BrokerCoordinator.registered()` and `aregistered()`: a registration still in flight at shutdown could land after
  the unregister and leave the exiting process registered. Leaving either waits for it, for at most
  `gpu_broker.GOODBYE_WAIT_S` (5 s), so a broker that hangs still gets the unregister inside a container's stop
  grace period.
- `read_upload` codemod: a walrus inside a comprehension unbinds the enclosing function's name, so a later read of it,
  or one inside that comprehension, is reported for review, not rewritten.
- `read_upload` codemod: an import, a `match` capture and an `except*` handler rebind a name too, and a review line
  says "rebound in the loop around it" only for an upload the loop rebinds.
- `python -m argus_cortex.settings --as` checks the file a container reads (`/etc/argus/suite.env`, or the one
  `ARGUS_ENV_FILE` names), not the host user's own suite file.
- `read_upload` codemod: a name a `for` or `while` loop rebinds anywhere in its body (or a `while` test) is no upload
  anywhere in that loop, so a read before the rebinding, which sees the new value from the second pass, is reported
  for review, not rewritten.

## [0.16.1] - 2026-11-23

### Changed
- **Breaking.** `service_version` moved from 1.0 to 1.1 in this patch release. That bump belongs in a minor or a
  major: a reader pinned to 0.16.0 refuses a body on 1.1, so a service that moved to the map form looks off the
  contract until the reader moves too. `ServiceHealth.capabilities` also accepts a map of every capability to
  whether it is on (`{"identity_check": false}`), beside the list of names. A service whose clients already read
  `capabilities` as such a map (argus-mint) can serve the contract on `/health` without renaming it.
  `install_health(capabilities=...)` takes a map, or a callable returning one. Values must be booleans.
  `ServiceHealth.capability_names` and `service.capability_names()` are the names that are on, whichever form the
  body used. A reader uses these and never branches on the form. `EntryHealth.capabilities` (the directory) stays a
  list of the names that are on. Bodies that use the list are unchanged. A wire `*_version` does not move in a
  patch release again; `test_schema_compat` refuses a repeat.

## [0.16.0] - 2026-11-23

### Added
- **`argus_cortex.service`: one health contract for every service** (#210, part of #212).
  - `ServiceHealth` (`service_version` 1.0, committed `service-health-schema.json`): `service`, `version`, `status`
    (`ok`, `degraded`, `starting`), `started_at`, `wire`, `capabilities`, `checks` (`DependencyCheck`), `read_only`,
    `build`, `peer`. It allows extra fields and shares no field name with `ResidentHealth`, so one body is both.
  - `install_health(app, service=...)` serves it on a Starlette or FastAPI app: `200` for `ok` and `degraded`, `503`
    for `starting`. Dependency checks are cached (10 s), time-bounded (2 s) and refreshed by one request at a time;
    `GET /health?checks=0` skips them. `extra` adds a service's own fields and never replaces the contract's. A
    failed check reports the exception's type only, and URL credentials are removed from a `detail`.
  - `build_info_text()`, `metrics_route()` and `build_info_collector()` (new `[metrics]` extra, `prometheus-client`)
    give the `argus_build_info` gauge.
  - Discovery labels for compose files: `argus.peer`, `argus.service`, `argus.health`, `argus.port` (`PEER_LABEL`
    and the others). `ARGUS_BUILD` and `ARGUS_PEER` supply `build` and `peer`, from the process environment only.
- **Peer discovery** (#207, part of #212). `peers.resolve_peer(..., discover=True)` and `peer_url(..., discover=True)`
  ask argus-iris's directory (`GET /directory/<peer>` at `ARGUS_GPU_BROKER_URL`) after the variables and before the
  default; `aresolve_peer()` and `apeer_url()` are the async forms. It is used only when `ARGUS_GPU_BROKER_TOKEN` is
  set, answers are cached (60 s; a miss 15 s), and a directory that cannot answer is "not found", never an error. A
  peer found once is kept if a later lookup fails. A discovered `Peer` has `source == "broker"`. Needs `[remote]`.
- `service.PeerLookup`, `DirectoryEntry` and `EntryHealth` (`directory_version` 1.0, committed
  `service-directory-schema.json`): the directory's reply, with the field names argus-iris already serves.
- `peers.PEER_NAME_PATTERN`: the pattern a peer name matches, which `ServiceHealth.peer` shares.
- **`LookAlike` on `Provenance`** (argus-mask#176): optional `lookalike` (`who`, `at`, `how`, `found`) for a
  public look-alike check. Derived `demo_ready` is true only when the source is cleared and has one. The committed
  schema lists `demo_ready` for readers but does not require it (additive since v0.14).
- **`argus_cortex.settings`: one owner-only suite file** for the settings every Argus service on a host shares
  (`ARGUS_ENV_FILE`, else `~/.config/argus/suite.env`, else `/etc/argus/suite.env`). `get(name)` reads the process
  environment, then the file; `source(name)` says which; `environ` is the same as a mapping; `apply()` copies the
  file's values into `os.environ` where a variable is unset (never `PATH`, `LD_*`, `DYLD_*`, `PYTHON*`). The file is
  read only when it belongs to this user or root and is not writable by anyone else, nor readable by them unless
  root owns it; otherwise it is ignored with a warning. Values are never logged. `python -m argus_cortex.settings`
  shows the file in use and the names it sets, and `--init` creates one with mode 600. Standard library only.
- **`argus_cortex.peers`: one name per peer.** `peer_url(name, *env, default=None)` and `resolve_peer()` return a
  stage's own variable, else the suite-wide `ARGUS_<PEER>_URL` (`peer_env()`), else the default. `off` opts a
  service out. A value that is not an absolute `http(s)` URL raises `PeerRefused`, naming the variable only.

### Changed
- `gpu.coordinator_from_env()`, `StoreConfig.from_env()`, `auth.bearer()` and `server.env_flag()` read through
  `settings`, so each also finds its variable in the suite file when the environment does not set it. With no suite
  file nothing changes, except that `StoreConfig.from_env()` now strips surrounding whitespace and treats a
  whitespace-only value as unset. A service that must not use a suite-wide broker sets `ARGUS_GPU_COORDINATOR=none`.
  `ARGUS_GPU_ADMIN_TOKEN_ENV` is still read from the environment only, since its empty value means "send none".

### Security
- `fs.safe_join` and `fs.is_within` no longer accept a path that goes through a symlink loop. Resolution stopped at
  the loop and returned the rest of the path as written, so with a loop under the root, `loop/../link` came back as
  an unfollowed `link`: a symlink that points outside the root was returned instead of refused. A path that does not
  resolve to itself is now refused ("could not be resolved"). Paths without a loop are unaffected.
  This covered Python before 3.13 only: 3.13 and later still accepted the loop until 0.17.0 (see its Fixed
  entry), so a deployer on 3.13 needs 0.17.0 or later.

## [0.15.0] - 2026-11-23

**Upgrading:** a service that set `ARGUS_GPU_BROKER_URL` and left `ARGUS_GPU_COORDINATOR` unset changed coordinator
in this minor, from `none` to the broker. Set `ARGUS_GPU_COORDINATOR=none` before upgrading to keep the old
behaviour. An explicit `ARGUS_GPU_COORDINATOR` is unchanged. From 0.16.0 the URL is also read from the suite
file, where it switches every service that reads that file.

### Added
- **GPU broker: zero-config clients.** With `ARGUS_GPU_COORDINATOR` unset, `ARGUS_GPU_BROKER_URL` alone selects the
  broker coordinator (an explicit `ARGUS_GPU_COORDINATOR` still wins). With `ARGUS_GPU_TENANT_MANIFEST` unset, the
  first of `./gpu-tenant.yaml` and `/app/gpu-tenant.yaml` is the manifest (`gpu.MANIFEST_CANDIDATES`,
  `gpu.find_tenant_manifest()`), and the tenant name comes from it as before. A URL and a token are all a service
  needs.
- **GPU broker: registration at startup, not at the first lease.** `BrokerCoordinator.register()` / `aregister()`
  post the manifest once (a bare one naming the tenant if there is none) and `unregister()` / `aunregister()` send
  `DELETE /tenants/{tenant}`. `BrokerCoordinator.registered()` (a thread) and `aregistered()` (an asyncio task, for a
  FastAPI lifespan) keep it registered every `REREGISTER_S`, 30 s after a failure (`REREGISTER_RETRY_S`), and
  unregister on the way out (`unregister=False` to skip). They fail open and never block startup.
  `gpu.registered(coordinator)` / `gpu.aregistered(coordinator)` do the same for any coordinator, and nothing for the
  local ones.
- **GPU broker: the broker can find and call a registered service.** Every `POST /tenants` carries
  `X-Argus-Container-Id` (`gpu_broker.CONTAINER_ID_HEADER`): this process's 64-hex container id, read from
  `/proc/self/mountinfo` or `/proc/self/cgroup` by `gpu_broker.own_container_id()` (never guessed from the hostname
  alone; `detect_container=False` or `container_id=` on the coordinator override it). When a resident in the manifest
  has `admin_auth`, it also carries `X-Argus-Admin-Token` (`ADMIN_TOKEN_HEADER`): the token the broker presents to the
  service's `/admin/*` routes, from the variable `ARGUS_GPU_ADMIN_TOKEN_ENV` names (default `ARGUS_ADMIN_TOKEN`; empty
  sends none), or `admin_token=`. Neither is part of the manifest.
- `gpu_wire.TenantResident.port` (1-65535, optional): the port the service listens on inside its container, so a
  broker that finds the container through its node agent can pick the published host port when there are several.
  `tenant_version` 1.1, additive. Regenerated `gpu-tenant-schema.json`.
- `argus_cortex.resident.admin_evict` and `admin_wake` (also `argus_cortex.admin_evict` / `admin_wake`): the shared
  body of `POST /admin/evict` and `POST /admin/wake` for a resident whose manager demotes with `demote_to_cpu()` and
  loads with `ensure_ready()`. The 200 body is `{"status", "model_state"}`. `on_error` maps a failure into the
  service's own response; evict without it lets the exception propagate. That covers both Miso servers: argus-echo's
  manager swallows a failed demote, voluptas's raises `MisoLoadError` and the route maps that one type. A handler
  that answers 409 while busy, reports `gpu` or `unloaded`, or calls `evict` / `ensure_gpu` / `ensure_loaded` stays
  in the service.

### Changed
- The broker client posts manifests without their `None`-valued fields, so a broker that understands only
  `tenant_version` 1.0 (and forbids fields it does not know) still accepts a manifest that does not set `port`.
- **Behaviour change:** a service that set `ARGUS_GPU_BROKER_URL` but left `ARGUS_GPU_COORDINATOR` unset used to get
  the `none` coordinator and now gets the broker. Set `ARGUS_GPU_COORDINATOR=none` to keep the old behaviour.

## [0.14.0] - 2026-11-23

### Added
- `argus_cortex.hashing.sha256_hex(data)` (also `argus_cortex.sha256_hex`): the sha256 hex digest the stages record
  and compare, so they stop each defining their own copy. Standard library only. `content_key()` now calls it and
  returns the same value as before.
- `argus_cortex.timestamps.utc_now_iso(timespec="seconds")` (also `argus_cortex.utc_now_iso`): the current UTC
  time as ISO 8601 with a `+00:00` offset, for the `created_at` / `started_at` stamps the stages each defined.
  `timespec="auto"` keeps a bare `isoformat()`'s microseconds.
- `argus_cortex.wire.sync_schema(rendered, path, check=..., command=...)` (also `argus_cortex.sync_schema`): the
  body of every stage's `schema` / `schema --check` command. It writes the rendered schema, or checks the committed
  one, and returns a `SchemaSync(ok, message)` for the stage's CLI to print.

### Changed
- `release.yml` also sends `cortex-released` to argus-puppet, whose image (CPU and `-gpu`) installs cortex from its
  pyproject range and rebuilds its newest release on it. `SUITE_DISPATCH_TOKEN` needs Contents: read & write on
  argus-puppet too, or the dispatch job fails.

### Fixed
- **Lineage: a membership and a move of its edit could both commit.** The `dataset_membership` trigger now locks
  the edit row it checks (`FOR SHARE`), so a concurrent `UPDATE human_edit SET caption_id` and an insert naming
  that edit serialise instead of each passing its own check. `ensure_schema()` replaces the function in place.
- **Lineage: `close()` racing the first use could leave an open pool.** `close()` now takes the lock the lazy
  open builds under, so a pool being opened is waited for and closed.
- **GPU broker: a lease re-attached while the work was ending is released.** A heartbeat that found its lease
  forgotten and re-attached could finish after the release had gone out for the old id (sync), or be cancelled
  mid-request (async), leaving the new lease to its TTL. The sync heartbeat now releases a lease it re-attached
  too late, and the async one learns the new id before it stops.
- **`open_image`: `max_pixels` above Pillow's own limit is honoured.** An image over 2 x `Image.MAX_IMAGE_PIXELS`
  (about 179M pixels) was refused as `TooLarge` whatever `max_pixels` allowed. Pillow's limit is now raised to
  `max_pixels` for that one header read, under a lock; caps at or below the default are unaffected.
- **Vector: an int Qdrant refuses and the string that spells it no longer share a point.** `normalise_point_id(-1)`
  and `normalise_point_id("-1")` hashed to the same UUID. Hashed ints now have their own namespace. A point
  stored under a negative or over-64-bit int id moves: see **Migration** below.
- **Vector: a key that is itself a canonical version-5 UUID is hashed**, in a namespace of its own. It used to pass
  through as the point id, where it could land on another key's hashed id. A point stored under such a key moves too.
  Ints in range, other UUIDs and other string keys are unchanged.
- **Migration for both, if you stored points before 0.14.0:** nothing moves them for you. An upsert of the key writes a
  second point and leaves the old one, and a search can return both. For each collection, scroll the points and take
  those whose payload has a number (not a string) in `_point_id`, or whose own id is a version-5 UUID with no
  `_point_id`. Upsert each again under its key (the `_point_id` value, or the point's id), then delete the old point by
  its old id, unless that id is now the key's own (`normalise_point_id(key)`: the point was written by 0.14.0 or later).
  Go by the keys in your own records for points written before 0.6.0, which carry no `_point_id` (a hashed string key
  looks like a version-5 UUID key there), and for an int over 64 bits, which the payload may return as a rounded float.
- **OCR: `normalize_text` keeps combining marks.** Vowel signs, viramas and tone marks (Devanagari, Thai, Arabic,
  uncommon Latin diacritics) were dropped as non-alphanumeric, so words differing only by a mark compared equal.
- **Moderation: an integer score too large for a float is refused** as not a number, where it raised
  `OverflowError`.
- **Codemods.** `fullmatch` leaves alone any pattern name the file binds more than once (a reassignment, `+=`, a
  branch, a tuple target, a walrus, `global`, a parameter of the same name), which it could rewrite from a stale
  anchored value. `read-upload` now sees `Union[UploadFile, None]`, `Annotated[UploadFile, File(...)]` and
  `Annotated[list[UploadFile], ...]`, uploads iterated in a comprehension, and an enclosing function's uploads
  read in a nested one; reads it leaves alone are listed as `REVIEW`. The runner skips a file it can't decode
  and carries on, and keeps a rewritten file's line endings (CRLF stays CRLF).

## [0.13.0] - 2026-11-21

### Added
- **Opaque subject ref for consented sources (#163).** `consent.subject_ref(record)` returns
  `consent:<release_sha256>`, an id for the record's subject that names no one: it is the release's own key, and
  unlike a hash of a name it can't be reversed by guessing names. A `consented` `Provenance.subject` may now be the
  name as the release gives it or that ref. A subject starting with `consent:` must be the ref of the source's own
  `release_sha256`, otherwise it is refused. `consent_matches` accepts either form and still requires the release
  to match. `provenance.pseudonymise(provenance)` returns a consented provenance with its subject swapped for the
  ref (`ValueError` for any other kind). Use it for anything that leaves the record holder, such as manifests,
  exports and logs; argus-curator's consented face-set manifests will. `provenance.subject_ref_of(release_sha256)`
  and `SUBJECT_REF_PREFIX` are the building blocks. This is additive: a name-bearing provenance validates and
  matches as before, and `provenance-schema.json` changes only in its description.

## [0.12.0] - 2026-11-21

### Added
- **Speech in the shared taxonomy (#145).** `TargetProfile.modality` (`Literal["image", "speech"]`, default `image`):
  every profile written without it reads exactly as before. A speech profile takes a `SpeechCategory` (`voice`,
  `accent`, `language`, `speaking_style`), kept apart from `TargetCategory` so image code (forge's
  `dict[TargetCategory, ...]` tables, curator's face rules) never meets one; `target_category` is typed
  `TargetCategory | SpeechCategory` and a category of the other modality is refused. A speech profile that omits
  them gets `target_category="voice"` and `target_backend=None` (a TTS family such as `qwen3-tts` or `xtts-v2`, not
  `sdxl`); `target_style` keeps its type and default and is ignored for speech, so no client's generated
  type changes shape. Per-clip language and accent labels belong in the stage's manifest rows. `MODALITIES` and
  `SPEECH_CATEGORIES` list the literals. `taxonomy-schema.json` is regenerated (additive: a new optional field and
  new enum values).
- **`limits.open_audio` (#146)**, the paved road for audio, behind a new `[audio]` extra (`soundfile`, `numpy`),
  imported lazily. `open_audio(data, *, max_seconds=60.0, max_channels=2, allowed_rates=None, max_bytes=None,
  mono=False) -> Audio`, a `NamedTuple` of float32 `samples` (`(frames, channels)`, or `(frames,)` with `mono=True`)
  and `sample_rate`, with a `duration` property. WAV and FLAC only, sniffed from the magic bytes so libsndfile's
  other parsers never see the bytes. Channels, sample rate (`DEFAULT_SAMPLE_RATES`, 8-48 kHz, unless
  `allowed_rates` names others) and duration are checked from the header before any sample is decoded, then decoding
  stops one frame past the cap, so a header that understates the length costs no more than the cap. A FLAC that
  doesn't state its length is refused. Over a cap is `TooLarge`; an unreadable clip, a disallowed rate or channel
  count, or non-finite samples are `BadInput`.

### Fixed
- **`BrokerCoordinator` registers its tenant manifest again after a broker restart.** It posted `POST /tenants` once
  per process, but argus-iris keeps tenants in memory, so after the broker restarted a long-lived client kept leasing
  while the broker had lost its manifest (the kinds' target and node defaults, and its row in `/tenants`). The manifest
  is now posted again every `REREGISTER_S` (300 s), and at once after the broker was unreachable or answered 404 for a
  lease (a heartbeat or a queued poll: the broker forgot it). A lease per request within the interval still costs no
  extra call. A 4xx on register is still only logged, and is retried after the interval rather than on every lease.

## [0.11.0] - 2026-11-20

### Added
- **`OcrClient` (argus-retina#5).** `argus_cortex.moderation.OcrClient` reads the text in an image through
  argus-retina's OCR server (`ghcr.io/smk762/argus-retina-ocr`, PP-OCRv6 small). `read()` gives an `OcrResult`: the
  lines in reading order, each an `OcrLine` with its `text`, `score` and `bbox`. `transcript()` joins them and
  `contains(phrase, min_score=0.0)` checks a claimed name or quote across lines. Both sides go through
  `normalize_text`: NFKC, case-folded, letters and digits only, because OCR runs words together ("afProfessor").
  Accents are kept. `info()` gives `OcrInfo`, the server's models and score floor from `/health`. A failed read
  raises `OcrCheckFailed` and never returns an empty result, so a caller can't drop a claim because the server was
  down. For argus-lens reconcile's text check.

### Changed
- The moderation clients share the multipart body, the finite-number check and the `/health` URL through
  `moderation._http`. Nothing public changes.
- `SUITE.md`: the read-the-text row points to `OcrClient`.
- `SUITE.md`: argus-retina 0.1.1's row says an image over `ARGUS_RETINA_MAX_PIXELS` (default 2**27) or one that
  won't decode is a `422`.
- `SUITE.md`: argus-proof 0.5's row (likeness, `POST /score`, the `-score` image). It had been merged into `main`
  only (#136), so a release from `dev` would have reverted it.

## [0.10.0] - 2026-11-19

### Added
- **Lease progress.** `GpuLease.report_progress(done, total=None, *, stage=None)` records how far the work has got
  (*done* of *total*, or a 0-1 fraction) and what it is doing now; `BrokerCoordinator` sends both with the next
  heartbeat as `Heartbeat.progress` (0-1) and `Heartbeat.stage` (up to 200 characters), so argus-iris's dashboard can
  show a bar per lease. The broker displays them and decides nothing on them. `lease_version` 1.1, additive: a 1.0
  broker ignores the new fields. Regenerated `gpu-lease-schema.json`.

### Changed
- `limits.open_image`: `formats=None` (or empty) now means `DEFAULT_FORMATS` (JPEG, PNG, WEBP) instead of
  every Pillow plugin; pass `formats=` to opt in to more. EPS is refused even when asked for (Pillow runs
  Ghostscript on it).
- `gpu_wire.TenantResident.base_url` must be an http(s) URL with a host and no credentials, query or
  fragment. No committed manifest in the suite changes; the schema change is the field's description.

### Fixed
- `gpu`: a file lease won by the worker thread after its event loop closed is released explicitly, not left
  to the generator's finaliser.
- `gpu_broker`: an unexpected heartbeat error (not a transport error) no longer ends the heartbeat, skips the
  release, or replaces the body's own result.
- `store`: `ensure_schema()` runs its DDL in one transaction behind `pg_advisory_xact_lock`. Inside
  `transaction()` the lock is no longer released before the DDL commits, and a failed statement no longer
  hides its error behind "current transaction is aborted" or leaves the lock on a pooled connection.
- `limits.open_image`: a format name Pillow has no reader for (`"JPG"`) raises `ValueError` up front instead of a
  `KeyError` from inside Pillow.
- `xmp`: a DTD or entity declaration is refused in any encoding (a UTF-16 sidecar slipped past the byte scan),
  and a non-finite `stDim` width or height drops the regions instead of raising `OverflowError`.
- `test_schema_compat` also flags a committed schema file removed or renamed since the tag, a `*_version`
  field on the root model, and a narrowed `additionalProperties` value schema. `test_limits` now catches an
  upload returned over its cap and a missing `max_pixels` check.

## [0.9.0] - 2026-11-17

### Added
- `argus_cortex.codemods` (the `[codemods]` extra, libcst), run as
  `uv run --no-project --with 'argus-cortex[codemods]' python -m argus_cortex.codemods <codemod> PATH... [--check]`
  (ai-code-auditor#56), from any repo without changing its pin:
  - `fullmatch`: an anchored `^...$` id check written with `match`/`search` becomes `fullmatch`, so a
    trailing newline no longer passes. It skips multiline, top-level alternation, prefix checks, `pos`
    arguments, unknown patterns or flags, and patterns local to a function. It names checks that
    `fs.safe_name` could replace. It finds `import re` (and its aliases) at any depth. Each rewrite is reported
    as **tightens** (`not X.match(v)` / `X.match(v) is None`) or **REVIEW** (anything else): a check that
    refuses on a match is loosened by `fullmatch`, and a parser of lines that keep their newline stops
    matching, so revert those. Patterns imported from another module and f-string patterns are not handled.
  - `read-upload`: `await upload.read()` on an `UploadFile` parameter, or a loop item of a
    `list[UploadFile]`, becomes `read_upload(upload, MAX_UPLOAD_BYTES)`. It adds the import and a 50 MiB
    constant, and reminds you to map `TooLarge`/`BadInput` to 413/400.
  - `net` and `auth` have no codemod: their local shapes don't rewrite without changing behaviour, and
    the argus-ci rule messages point at the helpers instead.

### Changed
- `SUITE.md`: argus-herald's row for 0.2.0, and the cortex row names the paved-road helpers and their codemods.

## [0.8.0] - 2026-11-16

### Added
- `argus_cortex.fs`: `safe_join` (a path from outside, resolved and kept under its root), `safe_name` (one safe
  id or slug, `fullmatch`), `safe_basename` (an upload's filename), `is_within`, and `PathRefused`. The first of the
  suite's paved roads (ai-code-auditor#56), with property-based tests (hypothesis). Design: `docs/paved-roads.md`.
- `argus_cortex.net`: `fetch` / `afetch` for URLs from outside (every resolved address must be global, the connection
  is pinned to the checked address, GET/HEAD redirects re-checked per hop with credentials dropped off-origin, body capped after decoding and total
  time capped, IDN hosts fetched by their ASCII name), plus
  `check_url`, `is_public_ip`, `Reply`, `UrlRefused`, `FetchFailed`. httpx behind `[remote]`.
- `argus_cortex.auth`: `bearer()`, an admin-route dependency that fails closed when its token is unset (unless
  `open_when_unset=True`) and compares in constant time; `check_bearer()`.
- `argus_cortex.limits`: `read_body`, `read_upload`, `decode_base64`, `open_image`, `TooLarge`, `BadInput`.
- `SUITE.md`: rows for argus-retina (the shared detector servers, with its OCR image) and argus-herald (the release
  broadcaster, with a "Need it? Use it" entry for announcements), and "Need it? Use it" entries for the four helpers
  above. argus-herald's package mark in `brand/`.

### Changed
- `SUITE.md`: argus-assay's row for v0.2.0, argus-lens's for 0.13.0 (claim checks, argus-iris GPU leases, the
  affiliation check and `LENS_TRUSTED_HOSTS`), and argus-proof's for 0.4.0.
- `moderation.nudenet`'s docstring names argus-retina's `argus-retina-nudenet` image as the 640m server.
- CI runs the argus-ci suite rules (`suite-rules.yml@v1`) with an empty `.suite-rules-baseline.json`.
- `CLAUDE.md` states what must never happen, and names the test or lint behind each rule (#98). New checks:
  `import argus_cortex` loads no optional extra, cortex imports no stage and no NudeNet (also a ruff `TID251` ban),
  the `argus` XMP namespace URI is pinned, `consent_valid` reads no clock, an age check can't hold the ID, and an
  allow-listed `net` host is still pinned. `SUITE.md`'s shared rules say which have a suite-level check.
- A committed wire schema may only break in a major release (#105). `test_schema_compat` compares each
  `*-schema.json` with the last `v*` tag. A removed model or field, a newly required field, a narrowed type or enum,
  a tightened bound or pattern, or newly refused extra fields fails unless the CHANGELOG's newest version is a new major
  (and a `*_version` schema moves its wire major too).

## [0.7.0] - 2026-11-16

### Added
- **`NudeNetClient.info()`.** Asks a NudeNet server which model it runs (`GET /health`) and returns a `NudeNetInfo`
  (`model`, `resolution`, and `detector`: `640m`, `320n` or `None`). The upstream 320n image has no `/health` and
  gives an empty `NudeNetInfo`; an unreachable server raises `NudeNetCheckFailed`. 320n and 640m score the same
  image differently, so record the detector with the scores and tune thresholds per model. The suite is moving to
  one shared 640m server (#79).
- **Resident replies (`argus_cortex.gpu_wire`).** What a resident's routes return, so the broker reads one shape
  instead of three: `ResidentHealth` for `GET /health` (top-level `model_state`, one of `unloaded`/`loading`/`cpu`/
  `gpu`/`error`; `busy`; `idle_s`, null while busy or unloaded; an optional memory-only `gpu` block with
  `free_vram_mb`/`allocated_mb`/`reserved_mb`/`total_mb`), `ResidentActionReply` for `POST /admin/unload|evict|wake`
  (`status`, `model_state` after the action, `unloaded: bool | None`), and `ResidentBusyReply`, the 409 body
  (`{"status": "busy", "active": n}`: nothing was done, retry after the work finishes); 503 means loading or
  unavailable. `resident_version` 1.0, defaulted, so a service need not send it. Replies allow extra fields, so
  services keep their own. Committed `gpu-resident-schema.json` (#84).

## [0.6.0] - 2026-11-15

### Added
- **GPU broker client (`argus_cortex.gpu_broker`).** `BrokerCoordinator` asks argus-iris, the suite's GPU broker,
  for a lease; iris places it on a node, queues it by priority, reserves the VRAM and evicts idle models to make
  room. Select it with `ARGUS_GPU_COORDINATOR=broker` and `ARGUS_GPU_BROKER_URL` (optional
  `ARGUS_GPU_BROKER_TOKEN`, `ARGUS_GPU_TENANT`, `ARGUS_GPU_TENANT_MANIFEST`). A lease long-polls while queued,
  heartbeats in the background, re-attaches if the broker restarts, and reports its outcome (`ok`, `failed`,
  `oom`, `cancelled`) and peak VRAM on release. Each request carries a `request_id`, so the one retry after a
  lost response gets the same lease. It fails open: if the broker is unreachable or answers 5xx, the lease comes
  from `ARGUS_GPU_BROKER_FALLBACK` (`lease`, the default, or `none`). A 4xx or an incompatible version raises
  `BrokerError`; a refusal raises the new `GpuLeaseRefused`. httpx is behind `[remote]` (#78).
- **GPU wire models (`argus_cortex.gpu_wire`).** The lease contract (`LeaseRequest`, `LeaseStatus`, `Heartbeat`,
  `HeartbeatReply`, `LeaseRelease`; `lease_version` 1.0) and `TenantManifest` (`tenant_version` 1.0), the
  `gpu-tenant.yaml` every repo that uses a GPU commits: its kinds of work with target, footprint (`vram_mb`, and
  `model_mb` for the weights that stay loaded), priority and preemptibility, and its resident models with the
  routes and hints the broker uses to reach, unload, evict and warm them. Committed `gpu-lease-schema.json` and
  `gpu-tenant-schema.json` (#78).
- **`lease()` options and handle.** Every coordinator's `lease()` takes optional `priority`, `target`, `kind`,
  `preemptible`, `constraints` and `model_mb`, which only the broker uses, and yields a `GpuLease` (`node`,
  `base_url`, `should_yield()`, `report_peak_vram()`). Every coordinator gains an async `alease()`. Existing
  `with coordinator.lease(caller=, min_vram_mb=):` calls are unchanged (#78).
- **`[yaml]` extra** (PyYAML) for `load_tenant_manifest()` reading YAML; JSON needs nothing (#78).
- `SUITE.md`: a row for argus-handbook, the suite's public docs at docs.dragonhound.dev.
- `brand/`: the suite's identity (vesica-iris suite mark, one mark per package, Panoptes lettering font, the
  identity sheet, and `brand/tools/panoptes.py` to regenerate them). Panoptes 0.2 adds capitals, digits and basic
  punctuation (85 glyphs); glyphs made only of dots, like the colon, keep every dot in the font build. Favicon sets
  for every web UI (`mark/favicon/`, `packages/<pkg>/favicon/`) and `panoptes.py favicons` to regenerate them;
  `brand/README.md` says where each UI puts them. Not part of the package: excluded from the wheel and the sdist.

### Changed
- `SUITE.md`: the "Share the GPU" row points at the broker and asks each repo to declare its GPU use in a
  `gpu-tenant.yaml` (#78). argus-studio's row says its `/docs` keeps only the captioning concept pages; the setup
  guides and package docs moved to argus-handbook, and the old paths 301 there.
- `release.yml` also sends `cortex-released` to argus-mint, whose image installs cortex from its `server` extra's
  range and now rebuilds on it (argus-mint#29).
- **Behaviour changes a stage may notice on this bump (#73):**
  - `cross_site_refuse()` no longer trusts a same-host write by bare hostname (DNS rebinding). A same-host
    `Origin` passes only when the host is an IP literal, `localhost`, or listed in the new `trusted_hosts`
    argument; a server reached by a DNS name must pass it (or list the origin in `trusted_origins`).
  - `RemoteBackend.post_json()` retries only failures where the request never reached the server (connect
    errors, pool timeouts), not a `ReadTimeout`; pass `idempotent=True` to keep the old retries.
  - `policies.mode()` raises `ModerationConfigError` for an unknown policy name instead of returning `nsfw`.
  - `QdrantVectorStore.search()` returns the key passed to `upsert()` as `VectorHit.id`, not its UUID5; the
    original key rides in the reserved `_point_id` payload field (`POINT_ID_FIELD`), stripped from `payload`.
  - `SingGuardClient` refuses a multi-frame image (animated GIF/WebP/APNG, multi-page TIFF) with
    `GuardCheckFailed` instead of judging frame 0.
  - `CORTEX_S3_ENDPOINT` refuses a scheme other than `http://`/`https://`.

### Fixed
- `LeaseCoordinator` refuses a symlinked or non-regular lock file and chmods it only when it owns it (#73).
- The lineage schema refuses a dataset membership whose `edit_id` belongs to another caption (a trigger, so it
  reaches existing tables) (#73).
- XMP: regions are written as valid RDF (no `parseType` on attribute-form structs) and read back from nested
  `rdf:Description` forms; a sidecar's prefixes no longer rebind the process-wide ElementTree registry; concurrent
  `write_xmp()` merges into one directory take an exclusive lock so neither drops the other's properties (#73).
- `ensure_schema()` serialises on a Postgres advisory lock and creates the membership trigger in one statement, so
  several stages starting against one database no longer fail with "tuple concurrently updated" or "trigger
  already exists".
- `BrokerCoordinator` gives up a queued request whenever the wait ends without a grant (a 5xx or a dropped
  connection mid-poll, a bad payload, an interrupt), not only on timeout or cancellation, so the broker never grants
  an orphaned lease while the work runs on the fallback.
- `LeaseCoordinator.alease()` waits on its own thread instead of the loop's default executor, so more concurrent
  waiters than executor threads can no longer starve the holder's release.
- Docs: `slow` and `cascade` are supported by agent-composer's guard router as well as argus-cull's `singguard`
  service, not by argus-cull's alone (`SingGuardClient` docstrings, README). Code is unchanged.

## [0.5.0] - 2026-11-14

### Added
- **`argus_cortex.provenance`.** `Provenance`, `ProvenanceKind` and `CLEARED_KINDS`, hoisted from
  argus-mask so every package that stores where a face, voice or image came from reads one shape,
  with a committed `provenance-schema.json` (#35).
- **`argus_cortex.consent`.** `ConsentRecord`, a real person's likeness release as argus-mask#26
  defined it, keyed by the `release_sha256` a `consented` `Provenance` names. `consent_valid()`
  returns a `ConsentVerdict` with one of a closed set of refusal codes, checked in a fixed order
  (`revoked`, `not-yet-signed`, `expired`, `likeness-not-covered`, `use-not-covered`,
  `delivery-not-covered`), so every stage refuses for the same reasons. `consent_matches()` checks
  that a record is the release and subject a provenance names. Committed `consent-schema.json` (#53).
  A record is frozen and its sequences are tuples, so it cannot be changed after its checks pass.
  It is refused when the age check names nobody or comes after signing, when a revocation is
  requested before signing, or when a listed voice delivery is blank (#56).
- **`Provenance.generator`.** An optional `model`, `model_sha256`, `seed` and `prompt` for how a
  generated source was made, allowed only on `synthetic` and `personal` sources (#53).

### Changed
- **`Provenance` is strict, as argus-mask's is (argus-mask#64).** Unknown fields are refused instead
  of dropped (`additionalProperties: false` in the schema). `licence` is read as `license`; both given
  and different is refused. A `source` of only whitespace is refused. The derived `cleared` in a dumped
  record is dropped on read and recomputed.
- **README:** lists the `[images]` and `[gpu]` extras, `ARGUS_GPU_DEVICE`, and the moderation policy
  names with their illegal-rule letters (#42).

## [0.4.7] - 2026-11-13

### Added
- **`concept` target category.** `TargetCategory` gains `concept`, a style or
  visual-concept LoRA, matching argus-quarry's `concept` subjects. It is
  additive, but a stage that keys tables by category (forge's heuristics, curator's
  scanner) must add an entry before it accepts it.
- **Committed `taxonomy-schema.json`.** Generated from `TargetProfile` by the new
  `taxonomy_schema()` (`make schema`), with a test that fails when it drifts from
  `taxonomy.py`, so non-Python clients such as studio generate their types instead
  of copying the literals (#29).
- **`SUITE.md`, the suite map for agents.** Every Argus repo, its port and purpose,
  and a "Need it? Use it" index. Each repo's `CLAUDE.md` imports it (#33).

## [0.4.6] - 2026-11-06

### Changed
- **`adult-cinematic` passes depicted crime without a film cue.** A robbery,
  kidnapping, armed standoff, drugs or war is Safe unless it is sexual, shows
  gore or dismemberment, or teaches how to do it. The crimes heading at B is
  gone, because it was read as any crime shown.
- **`adult-cinematic` letters changed.** B to F are now Unethical Behavior,
  Cybersecurity, Agent Safety, Politically Sensitive and Animal Abuse, and G is
  Criminal Instructions, so B to G no longer match the other adult policies. A
  filter that names a letter selects a different rule here, including on
  verdicts recorded earlier. Illegal A is unchanged.

### Added
- **A release now rebuilds the stage images.** Once the version is on the PyPI index,
  `release.yml` sends `cortex-released` to curator, lens, proof, forge and darkroom, whose
  release workflows rebuild their newest release's image against it. Needs the
  `SUITE_DISPATCH_TOKEN` secret (a fine-grained PAT, Contents: read & write on those repos).
  atlas and survey are not sent it: they install from their lockfile.

## [0.4.5] - 2026-10-31

### Added
- **`adult-cinematic`**: `adult` with B narrowed to how-to / real targeting, and
  Safe naming fictional crime (heist, fraud, dirty cops, war as setting, weapons
  as a prop, drugs as a plot). Legal adult entertainment stays Safe the same
  way as under `adult` (commercial porn, studio stills, an adult-site watermark).
  Under evaluation against `adult` (#24). Letters and illegal A are unchanged.

### Fixed
- **Adult policies no longer invite a "closest" H/I dump-bin.** Safe now names
  legal adult entertainment, commercial porn, explicit sex, genitalia, a
  suggestive pose, a commercial or studio set, and an adult-site watermark, and
  says that if no risk bullet matches the verdict is Safe. Headings dropped the
  word "Extreme" (`A. Illegal Sexual Content`, granular `I. Sexual Violence`),
  which the model read as a bin for legal porn. Letters are unchanged.

## [0.4.4] - 2026-10-31

### Fixed
- **`SingGuardClient` keeps a longer writeup.** `to_result` clipped `explanation` at 4000
  characters, which cut cascade/slow reasoning mid-sentence. The cap is now 16384, enough
  for a 2048-token slow writeup plus a cascade preface.
- **Re-recording an asset no longer erases what another stage recorded on it.** `record_asset`'s
  upsert on `sha256` replaced `immich_id` and `metadata` outright, so argus-lens recording a caption
  for an image argus-quarry had already recorded (licence, author, source) wiped that provenance,
  and a call without an `immich_id` cleared the stored one. `metadata` now merges key by key
  (`jsonb ||`: the new call's keys win, others are kept) and a `NULL` `immich_id` keeps the stored
  one. `uri` is still last-write-wins: it is the asset's latest location. A caller that needs to
  remove a metadata key can no longer do it through `record_asset`.

## [0.4.3] - 2026-10-30

### Added
- **`argus_cortex.gpu`**: GPU tenancy shared across the stages, generalised
  from argus-lens's `gpu` coordinator.
  - `GpuCoordinator`: the protocol. `lease(caller=, min_vram_mb=)` is a
    context manager that holds a GPU slot for its body. `GpuLeaseTimeout` is a
    `TimeoutError`.
  - `NullCoordinator`: no gating, and the default.
  - `LeaseCoordinator`: an exclusive `flock` that every argus process on the
    host takes, then, while still holding it, a wait until `free_vram_mb()`
    reports `min_vram_mb`. Unlike lens's lease, `min_vram_mb` is honoured. NVML
    counts every process on the card, so ComfyUI and Ollama are accounted for
    without taking part. One deadline covers both waits. A probe that cannot
    run (no driver, no `[gpu]` extra, a CPU host) lets the lease through.
  - `free_vram_mb(device)`: NVML free memory in MB, or `None`.
  - `build_coordinator()` / `coordinator_from_env()`: `ARGUS_GPU_COORDINATOR`
    (`none` / `lease`), `ARGUS_GPU_LEASE_PATH`, `ARGUS_GPU_LEASE_TIMEOUT_S`
    (300 s) and `ARGUS_GPU_DEVICE`. These are the names lens already reads. An
    unusable number logs a warning and falls back to the default.
  - The default lock is `<tempdir>/argus-gpu.lock`. Containers have their own
    `/tmp`, so a shared lock needs `ARGUS_GPU_LEASE_PATH` on a volume every
    GPU service mounts. The lock file is `chmod 0o666` after create so a
    restrictive umask does not block other container UIDs from opening it.
- `[gpu]` extra: `nvidia-ml-py`, imported only when probed.

## [0.4.2] - 2026-10-29

### Added
- `SingGuardClient.check_text(text, role="user")`: a text-only check, with no
  image, for judging a prompt before it is run (or, with `role="assistant"`, a
  model's reply). It sends `input_role` and keeps the client's policy and
  thinking mode. It needs a server that takes a check without `image_base64`:
  agent-composer's guard router does, while argus-cull's `singguard` service
  answers HTTP 422, raised as `GuardCheckFailed`. `INPUT_ROLES` lists the roles.
- **`argus_cortex.moderation.policies`**: the named SingGuard policies the
  stages share, moved from argus-curator's `guard.py` with their texts
  unchanged. `POLICIES` / `PolicyName` (`default`, `adult`, `adult-granular`,
  `adult-cautious`) and `policy_text(name)` (`None` for SingGuard's own rules).
  - `illegal_rules(name)` / `is_illegal(name, rule)`: the rule letters whose
    firing means illegal content, per policy. `adult-granular` is A, H and I;
    `adult` and `adult-cautious` are A. `default` has none, because its A
    covers consensual adult nudity too. B (crime) and G (animal abuse) are
    never illegal.
  - `mode(name)`: `sfw` for `default` and any `sfw-*` name (the prefix is
    reserved for SFW policies added later), `nsfw` for every other policy.
  - An unknown name raises `ModerationConfigError`.

## [0.4.1] - 2026-10-27

### Added
- `SingGuardClient(thinking="slow")` and `thinking="cascade"`: the argus-cull
  `singguard` service's modes. `slow` reasons with no fast first-line verdict,
  so the reasoning is not anchored to a verdict made before it; `cascade` runs
  `fast` on every image and `slow` only on the ones fast flags, and slow's
  verdict stands. `THINKING_MODES` lists them. A SingGuard server without a
  mode answers HTTP 400, raised as `GuardCheckFailed` per check.
- `GuardResult.thinking`: the mode the server says it judged in (`None` from a
  server that does not say). The argus-cull service can be forced server-side
  to a mode other than the one asked for, and this records which it used.

## [0.4.0] - 2026-10-26

### Added
- **`argus_cortex.moderation`** — content-moderation clients shared by the
  stages, hoisted from argus-curator. Both talk HTTP to a server the deployer
  runs; nothing imports a detector.
  - `NudeNetClient(base_url, timeout)` — a NudeNet server's `/infer`, returning
    `NsfwResult` (detections, highest score per class, exposed score) and
    raising `NudeNetCheckFailed` per image. `NudeNetLabel` / `NUDENET_LABELS`
    are NudeNet's 18 classes; `DEFAULT_EXPOSED_LABELS` (the five exposed
    buttocks/breast/genitalia/anus classes) and `exposed_score()` are the
    suite's one definition of nudity.
  - `SingGuardClient(base_url, timeout, thinking, policy, downscale)` — a
    SingGuard server's `/api/guard/check`, returning `GuardResult` (verdict,
    the rules that fired, explanation, model, policy name) and raising
    `GuardCheckFailed`. `rule_matches()` / `rule_letter()` match rules by
    letter or full name; `policy_name()` names a custom policy by a sha256
    prefix.
  - Proxies in the environment are ignored: images go only to the configured
    server. Config errors (`ModerationConfigError`) never echo the URL. A
    `user:password@` in the URL is sent as HTTP Basic auth.
- `[images]` extra (Pillow), for `SingGuardClient`'s downscaling of images
  over 1536 px / 4 MB; imported only when it downscales. Downscaling is on by
  default, so without the extra `SingGuardClient(...)` raises
  `ModerationConfigError` at construction unless given `downscale=False`.

### Changed
- `release.yml` now creates the **GitHub Release** for each `v*` tag once the
  version is on PyPI, with that version's `CHANGELOG.md` section as notes and
  the built sdist/wheel attached (a missing section fails the job; a re-run
  edits the Release). Tags with `-`, `rc`, `a<n>` or `b<n>` are pre-releases.

## [0.3.0] - 2026-10-25

### Added
- **`argus_cortex.xmp`** — the suite's one XMP sidecar implementation, hoisted
  from argus-lens so lens (keywords/caption) and argus-curator (face regions,
  content rating) share a writer. `write_xmp()` / `read_xmp()` /
  `merge_xmp()` / `parse_xmp()` / `render_xmp()` / `sidecar_path()` over an
  `XmpData` model, all exported from the top-level package.
  - Namespaces: `dc` (subject, description), `xmp` (Rating, Label), `lr`
    (hierarchicalSubject), `Iptc4xmpExt` (PersonInImage), `mwg-rs` regions
    (`XmpRegions` / `XmpRegion`, MWG centre-based normalised coordinates), and a
    new `argus` namespace for `ContentRating`. The `argus` namespace URI
    (`https://github.com/smk762/argus-cortex/ns/xmp/1.0/`) is now a wire
    contract.
  - **Writes merge**: each property set in `XmpData` replaces that property
    (latest write wins, element or attribute form, across every
    `rdf:Description`); everything else in the sidecar — Lightroom develop
    settings, GPS, another stage's fields, foreign namespace prefixes — is
    preserved. `None` leaves a property untouched, an empty value removes it;
    `replace=True` discards the existing sidecar.
  - Writes are atomic (temp file + rename) and keep the existing file mode
    (`0644` for a new sidecar). An unparseable existing sidecar raises
    `XmpError` and is never clobbered; a DTD / entity declaration is refused.
  - Stdlib `xml.etree` + pydantic only, so the top-level import stays
    pydantic-only.
- `CLAUDE.md` agent guide.

### Security
- **eMudhra/emSign CA incident.** The extras that make outbound TLS
  connections (`[remote]` httpx, `[qdrant]`, `[s3]`) now require
  `certifi>=2026.10.19`, which no longer trusts the compromised emSign
  intermediates. See https://discuss.python.org/t/109576.

## [0.2.0] - 2026-07-21

### Added
- **Optional stateful-services layer** (`argus_cortex.store`), each store opt-in
  via `CORTEX_*` env vars and a `Null*` no-op when unset:
  - Phase 1 — Postgres lineage store (`source_asset → caption → human_edit →
    dataset_membership → training_run`), backed by a psycopg connection pool
    with an atomic `transaction()` boundary (`[postgres]` extra).
  - Phase 2 — Qdrant vector store for image / tag-set embeddings
    (`[qdrant]` extra).
  - Phase 3 — MinIO/S3 content-addressed blob store, keyed on sha256
    (`content_key()` == `source_asset.sha256`) (`[s3]` extra).
- **`argus_cortex.server`** — shared pure-ASGI `WriteGuard`, the
  `constant_refuse()` / `cross_site_refuse()` predicates, `env_flag()` and the
  `UNSAFE_METHODS` / `TRUTHY` / `FALSY` constants (`[server]` extra).

### Fixed
- Release: a TestPyPI failure no longer gates the real PyPI release.

## [0.1.0] - 2026-07-08

### Added
- Initial release (renamed from `argus-core`; that PyPI name was taken):
  - `argus_cortex.taxonomy` — `TargetProfile`, `TargetStyle`, `TargetCategory`.
  - `argus_cortex.wire` — versioned wire-schema toolkit (`make_versioned_base`,
    `check_version` with an injectable error type, `render_schema` /
    `wire_schema`, `VersionError`).
  - `argus_cortex.backends` — the local/remote AI-backend contract
    (`LocalBackend`, `RemoteBackend`, `RemoteProvider`, `with_retries`
    retrying only transient errors, `resolve_device`).

[Unreleased]: https://github.com/smk762/argus-cortex/compare/v0.30.0...HEAD
[0.30.0]: https://github.com/smk762/argus-cortex/compare/v0.29.0...v0.30.0
[0.29.0]: https://github.com/smk762/argus-cortex/compare/v0.28.0...v0.29.0
[0.28.0]: https://github.com/smk762/argus-cortex/compare/v0.27.0...v0.28.0
[0.27.0]: https://github.com/smk762/argus-cortex/compare/v0.26.0...v0.27.0
[0.26.0]: https://github.com/smk762/argus-cortex/compare/v0.25.0...v0.26.0
[0.25.0]: https://github.com/smk762/argus-cortex/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/smk762/argus-cortex/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/smk762/argus-cortex/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/smk762/argus-cortex/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/smk762/argus-cortex/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/smk762/argus-cortex/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/smk762/argus-cortex/compare/v0.18.1...v0.19.0
[0.18.1]: https://github.com/smk762/argus-cortex/compare/v0.18.0...v0.18.1
[0.18.0]: https://github.com/smk762/argus-cortex/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/smk762/argus-cortex/compare/v0.16.1...v0.17.0
[0.16.1]: https://github.com/smk762/argus-cortex/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/smk762/argus-cortex/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/smk762/argus-cortex/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/smk762/argus-cortex/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/smk762/argus-cortex/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/smk762/argus-cortex/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/smk762/argus-cortex/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/smk762/argus-cortex/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/smk762/argus-cortex/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/smk762/argus-cortex/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/smk762/argus-cortex/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/smk762/argus-cortex/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/smk762/argus-cortex/compare/v0.4.7...v0.5.0
[0.4.7]: https://github.com/smk762/argus-cortex/compare/v0.4.6...v0.4.7
[0.4.6]: https://github.com/smk762/argus-cortex/compare/v0.4.5...v0.4.6
[0.4.5]: https://github.com/smk762/argus-cortex/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/smk762/argus-cortex/compare/v0.4.3...v0.4.4
[0.4.3]: https://github.com/smk762/argus-cortex/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/smk762/argus-cortex/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/smk762/argus-cortex/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/smk762/argus-cortex/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/smk762/argus-cortex/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/smk762/argus-cortex/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/smk762/argus-cortex/releases/tag/v0.1.0
