# Paved roads: one safe helper per dangerous operation

Status: implemented in `fs`, `net`, `auth` and `limits` (ai-code-auditor#56). This note settles the behaviour of four shared helpers
before code depends on them. Each one replaces several local copies that grew separately across
the suite and disagree on the details.

A lint rule (argus-ci `suite-rules/`) catches the unsafe shape. These helpers are where the rule
sends people instead, so they have to be the shortest path: one import, one call, no
configuration needed for the common case.

Rules for all four:

- **Fail closed.** When the helper can't tell whether something is safe (a path it can't
  resolve, a host that won't resolve, a token that isn't configured), it refuses.
- **Raise each helper's own small error family**, subclassing `ValueError` for refused input
  (`PathRefused`, `UrlRefused`, and `limits`'s `TooLarge` / `BadInput` split so servers can tell
  413 from 400) and `RuntimeError` for upstream fetch failures (`net.FetchFailed`); `auth`
  dependencies raise Starlette's `HTTPException` (401/503) at the route edge. Messages never
  echo a secret or a full URL with credentials.
- **Stdlib first.** `fs` needs nothing; `net` needs `httpx` (the `[remote]` extra); `auth` and
  `limits` need Starlette (the `[server]` extra). The top-level `import argus_cortex` stays
  pydantic-only.
- **Property-based tests** (hypothesis) cover the hostile inputs, not just examples.

## 1. `argus_cortex.fs`: paths from outside stay under their root

```python
safe_join(root, user_path, *, allow_root=False, allow_absolute=False) -> Path
safe_name(value, *, pattern=SAFE_NAME, max_len=128) -> str
is_safe_name(value, *, pattern=SAFE_NAME, max_len=128) -> bool
safe_basename(filename) -> str
is_within(root, path) -> bool
extract_tar(tar, dest, *, drop_escaping_links=False) -> list[str]   # the links left out
PathRefused(ValueError)
```

| Question | Decision | Why |
|---|---|---|
| What is checked | The **resolved** path (symlinks followed) must be the root or under it | A lexical `..` check misses symlinks; `resolve()` doesn't |
| Return value | The resolved path | What was checked is what gets used (forge's lesson: checking one spelling and using another reopens the hole) |
| The root itself | Refused unless `allow_root=True` | Most callers want a file under the root; deleting or overwriting the root is the dangerous case |
| Absolute input | Refused unless `allow_absolute=True` (then it must still be inside) | Request input should be relative; a few callers legitimately take an absolute path already inside the root |
| Empty, NUL, `\` | Refused | NUL makes `resolve()` raise (a 500 in several servers today); `\` is a separator on Windows and never meant literally here |
| `~` | Not expanded | Request input shouldn't reach a home directory; `expanduser` belongs to operator config |
| Errors from `resolve()` | `OSError`, `RuntimeError` (symlink loop), `ValueError` become `PathRefused` | One error type, never a 500 |
| Single segments (ids, slugs) | `safe_name` uses `fullmatch` with an allow-list pattern that must start alphanumeric, so `.` and `..` can't match | `.match` with `$` lets a trailing newline through, which several id checks do today |
| Upload filenames | `safe_basename` keeps the last component across both `/` and `\`, then applies the `safe_name` rules but allows spaces | `Path(x).name` returns `..` for `..` and keeps control characters |
| Archives | `extract_tar` unpacks beside `dest`, checks every link again, then moves the tree in | The `data` filter alone let escaping links through on CPython 3.13.5, and `extractall` leaves what it wrote before refusing |
| Archive errors | Every refusal is a `tarfile.TarError`, and `dest` is left as it was | tarfile raises `KeyError` and `RecursionError` for malformed links |

Not covered: the size an archive unpacks to, and the check-then-use race (a symlink swapped in after the check). Callers that write
into a directory other users can write to need `O_NOFOLLOW`/`openat`, not this helper.

## 2. `argus_cortex.net`: outbound fetches can't be steered at the inside

```python
check_url(url, *, allow_hosts=()) -> CheckedUrl
fetch(url, *, method="GET", content=None, headers=None, allow_hosts=(), timeout=30,
      max_bytes=50 MiB, max_redirects=5, deadline=120) -> Reply   # .status .headers .body .raise_for_status()
afetch(...)  # the same, async
is_public_ip(ip) -> bool
open_peer(request, *, timeout, follow=()) -> HTTPResponse   # urlopen for an operator-configured URL; stdlib only
UrlRefused(ValueError), FetchFailed(RuntimeError)
```

| Question | Decision | Why |
|---|---|---|
| What is blocked | Every address that isn't **global** (private, loopback, link-local, CGNAT, multicast, reserved), checked on the **resolved** IPs; IPv4-mapped/compat IPv6, 6to4 and NAT64 forms are unwrapped and checked as IPv4 | Checking the hostname only (one local copy does) is beaten by any DNS name that points inside |
| Every address or one | **All** resolved addresses must be global | A name with one public and one private record is how a rebinding attack starts |
| Rebinding | The connection is **pinned** to the checked IP; the Host header and TLS SNI keep the original name | Checking then letting the client resolve again is a race |
| Redirects | Followed by hand for GET/HEAD, up to 5, each hop checked again; any other method gets the 3xx back | A public URL redirecting to a metadata address is the common bypass, and a POST body must never be re-sent to a host nobody checked |
| Error status | Returned in the `Reply`; `raise_for_status()` turns 4xx/5xx into `FetchFailed` | Callers that proxy a status need it; callers that don't call one method |
| Allow-list | Entries are `host` (any scheme and port), `host:port` (either scheme) or `scheme://host[:port]` (that origin only, the port defaulting per scheme); IPv6 bracketed; a malformed scheme entry (unknown scheme, a path, userinfo, a bad port) matches nothing. An allow-listed host skips the public-address rule but is **still resolved and pinned** | An allow-list is for internal services by name, not a way to switch off pinning; the scheme form lets a caller say "only the configured origin", so a redirect that only changes the scheme (#302) must pass the public-address rule |
| Userinfo in the URL | Refused | Different parsers disagree about where the host is |
| Body | Capped (`max_bytes`) after decoding; a declared `Content-Length` over the cap is refused before reading; gzip/deflate are inflated only up to the cap, and any other `Content-Encoding` is refused | The fetch must not become a memory exhaustion, and httpx inflates a whole network chunk before any cap is checked |
| Credentials on redirect | `Authorization`, `Cookie` and `Proxy-Authorization` are dropped on a hop to another origin | A public URL must not be able to redirect a caller's token to a host of its choosing |
| Time | Per-request `timeout` and an overall `deadline` across redirects | `timeout` alone is per read, so a slow drip never ends |
| Proxies | Ignored (`trust_env=False`) | An environment proxy would reach the inside on our behalf |
| Errors | `UrlRefused` with a generic message (the reason without the resolved address) | The message reaches clients; it shouldn't map the internal network |

Not covered: protocols other than http(s).

**A URL the operator configured** (a peer, a broker, a model server) is usually private, so the address rule doesn't
fit. `open_peer` stands in for `urlopen` and for the suite's hand-written openers and redirect handlers
(ai-code-auditor#771):

| Question | Decision | Why |
|---|---|---|
| Redirects | **Refused** unless `follow=` names the target: `SAME_ORIGIN`, or an `allow_hosts` entry | Owner decision. The operator vetted one address, and a redirect lets the peer pick another. The exception is written where the call is |
| What a refusal looks like | `HTTPError` with the 3xx code, not naming the target | `urlopen` callers already handle it; the target is the peer's text |
| A redirect that is followed | GET and HEAD only, never https to http; to another origin, only `Accept` and `User-Agent` go along | `urllib` turns a POST into a GET and copies every header, and an API key can sit in any of them |
| Schemes and proxies | http(s) only; environment proxies ignored | `urlopen` also opens `file:`, `ftp:` and `data:`; a peer call shouldn't leave through a proxy |
| Body | The caller's, through `limits.read_response` | One cap and one deadline for every `urllib` answer |

## 3. `argus_cortex.auth`: one token check that fails closed

```python
bearer(env_var="ARGUS_ADMIN_TOKEN", *, open_when_unset=False)  # a FastAPI/Starlette dependency
check_bearer(header, token) -> bool                           # the constant-time core
admin_bearer(env_var="ARGUS_ADMIN_TOKEN", *, listen_host: str | Callable[[], str | None] | None)  # bearer + the suite's one dev opt-out
admin_insecure_refusal(listen_host) -> str | None             # why the opt-out is off now (None: it applies)
ADMIN_INSECURE = "ARGUS_ADMIN_INSECURE"; PUBLISHED_BIND = "ARGUS_PUBLISHED_BIND"
ConsumerTokens(env_var, *, on_skipped=...)                    # "name:token" pairs; .pairs(), .consumer(header) -> name | None
consumer_bearer(tokens, *, insecure=None, listen_host=None, on_call=...)  # a dependency returning the caller's name
consumer_token_required(tokens, *, insecure=None, listen_host=None) -> bool  # for /health
loopback_only(listen_host) -> bool                            # listens on loopback and publishes on it: a dev opt-out's bind
published_on_loopback(listen_host) -> bool                    # weaker: for api_token's open_without_token
```

| Question | Decision | Why |
|---|---|---|
| Token not configured | **Refuse** (503 "admin token not configured") unless that one route passes `open_when_unset=True` | The `fail_open` class: an unset token closes the route. There is no auth codemod; someone writes the flag on that route |
| The suite file exists but is unusable (unsafe permissions, unreadable, not text), or `ARGUS_ENV_FILE` names one that doesn't exist, and the token isn't in the environment | **Refuse** (503), whatever opt-in the route has; the same for `api_token` and `consumer_bearer`. The log gives the file, what is wrong and how to fix it (section 3b), when the check is made and at most every five minutes while requests are refused | The file may hold the token, so this is not "not configured" ([ADR-0025](adr/0025-an-unusable-suite-file-closes-the-routes-its-token-guards.md)). The reply only points to the log. |
| Routes that mutate or delete | Never `open_when_unset=True` | `POST /admin/evict`, `/admin/unload`, `/admin/wake`, `DELETE /tenants` and any other write stay closed when the token is unset. The flag is only an operator-named read-only route |
| A network-reachable service | Admin routes stay closed when the token is unset, the same rule as `api_token` | `open_when_unset` is meant only for a loopback-bound read-only route, as `open_without_token` is. **The helper can't check that**: `bearer` takes no listen host, so a `True` opens the route wherever the service listens. The caller computes it from its bind (`is_loopback_host`), argus-ci's `admin-fail-open` rule flags a literal `True`, and a dev opt-out goes through `admin_bearer`, which does check the bind per request |
| Comparison | `hmac.compare_digest` on UTF-8 bytes | `==` leaks through timing; `compare_digest` on `str` raises on non-ASCII |
| Header format | `Authorization: Bearer <token>`, scheme case-insensitive, surrounding whitespace ignored | RFC 6750; comparing the whole header string rejects valid clients |
| Wrong or missing token | 401 with `WWW-Authenticate: Bearer` | What clients expect for bearer auth |
| Shape | A per-route dependency, not middleware | Admin routes are a handful per server; read routes stay open |
| Renamed variable | `env_var` may be a declared `Setting`; its aliases are read after the name | A token renamed to `ARGUS_<SERVICE>_<NAME>` (ADR-0010) keeps working under its old name |
| A dev opt-out for admin routes | `admin_bearer`, never a hand-written one: open only while the token is unset **and** `ARGUS_ADMIN_INSECURE` is exactly `1` **and** `listen_host` is loopback **and** `ARGUS_PUBLISHED_BIND` is set and loopback, all read per request (`listen_host` is a host string, `None`, or a zero-argument callable evaluated per request; `None`, `""`, or a callable returning `None` is treated as unknown and stays closed) | Six repos wrote this by hand (ai-code-auditor#771) with two flag names, three ways of parsing the flag and bind checks in two of them; the reference is at least as strict as each (`tests/test_auth_admin_oracle.py`) |
| The opt-out's name | `ARGUS_ADMIN_INSECURE`, the name with more uses across the suite (97 lines in 3 repos against 68 in 2 for `ARGUS_ADMIN_OPEN`, 2026-12-12). `ARGUS_ADMIN_OPEN` was read, with a warning, in 0.21.x only, and is ignored from 0.22.0 | One name, so one suite rule can find every use; the old name had a release of warnings, and ignoring it now fails closed |
| The opt-out's value | Exactly `1` (whitespace stripped). `true`, `yes` and any typo stay closed and the 503 says so | The strictest parse among the copies; a value nobody meant as "open" never opens |
| A container | The opt-out never applies when the server listens on `0.0.0.0` | Every container on its network reaches it, whatever compose publishes, so in compose the token is required |
| Neither token nor opt-out | `503` naming the token variable and what the opt-out still lacks; never a value | "Closed" should say how to open it, so nobody reaches for `open_when_unset=True` instead |
| `open_when_unset` | Stays public, unchanged | Owner decision (ai-code-auditor#771). The suite rule flags a literal `True` outside cortex, so new uses go through `admin_bearer` |
| A route that must know who is calling | `consumer_bearer`: one variable of `name:token` pairs, one token per service, and the dependency returns the name. No usable pair is `503`; a missing or unknown token is `401` | A shared token can't say who deleted something, and rotating it means changing every caller at once (argus-echo's voice clones, smk762/argus-echo#401) |
| A bad entry in that list | Skipped, and reported once by its position: a malformed name, a token under 16 characters or not valid UTF-8, or a token an earlier entry has | One typo must not close the route to everyone else or give one token two names. The entry is never logged: it may hold a token |
| Its dev opt-out | Only if the route names one (`insecure=`), only while the variable is unset (a value with no usable pair is `503`), and only where `loopback_only` holds. `1`, `true` and `yes` count | Looser than `ARGUS_ADMIN_INSECURE`'s exact `1`, because argus-echo's documented values had to keep working; the bind check is the same |
| Its log | `on_call` gets the outcome, the route and the consumer's name, never a token. The route holds the path the client sent, so escape it | Each service keeps its own event names |

#### Migrating a hand-written admin check

No codemod: the local copies differ in shape (a pair of `bearer`s picked per request, a local header compare, a
`required=` switch). By hand, per server:

1. Replace the local check (`_require_admin`, `_admin_open_allowed`, `admin_insecure`, the `bearer(...,
   open_when_unset=True)` beside a closed one) with one module-level `require_admin = admin_bearer(listen_host=...)`.
   Pass the address the server listens on: the `--host` it was started with, or a callable reading `UVICORN_HOST`
   (`lambda: os.environ.get("UVICORN_HOST", "0.0.0.0")`), so an unset host counts as every interface.
2. A server with no dev opt-out at all (a token that is optional on a write route) uses `bearer()` instead: closed.
3. Rename `ARGUS_ADMIN_OPEN` to `ARGUS_ADMIN_INSECURE` in compose files, `.env.example` and docs, and set
   `ARGUS_PUBLISHED_BIND` beside it where a developer runs with the opt-out.
4. Delete the local flag parser and loopback check, and the repo's own test of them; keep a test that the admin
   routes answer 503 with no token.

argus-ci's suite rule `admin-fail-open` flags what is left: a literal `open_when_unset=True`/`open_without_token=True`,
a hand-written "token unset, let it through" branch, and the old flag name.

### 3a. Bind loopback; gate write routes with a service token ([ADR-0012](adr/0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md))

```python
server.DEFAULT_BIND = "127.0.0.1"
server.is_loopback_host(host) -> bool                       # net's; nothing resolved
server.api_token(env_var, *, open_without_token=False, exempt_paths=(), consumers=None)  # one app-wide dependency
server.api_token_required(env_var, open_without_token=False) -> bool     # for /health
peers.peer_token_env(name) -> str                           # "lens" -> ARGUS_LENS_API_TOKEN
peers.peer_token(name, *env) -> str | None                  # the caller's names, then ARGUS_<PEER>_API_TOKEN
peers.peer_auth_headers(name, url, *env) -> dict[str, str]  # {} over plain http to a host nobody allowed
```

| Question | Decision | Why |
|---|---|---|
| Bind address | `DEFAULT_BIND` unless told otherwise; an image binds `0.0.0.0` inside, compose publishes on `${<SVC>_BIND:-127.0.0.1}` | Exposure is a deliberate act (forge ADR-0010, curator ADR-0013); loopback is unreachable through a published port |
| Which requests need the token | Everything except `GET`, `HEAD`, and `OPTIONS` — unlisted HTTP methods and WebSocket upgrades require the token | Fail closed: a method nobody thought of is not a read |
| Exemptions | Matched on the route **template** (`/admin/unload`), never the request path | Another spelling of a URL must not pick up an exemption; admin routes hold their own token |
| Token set | Required everywhere, loopback included | A same-host proxy makes every caller look loopback; setting the token closes it |
| Token unset | `503` naming the variable, unless `open_without_token`, which only a loopback-bound service passes, as `is_loopback_host(bind)` | `api_token` takes no bind address, so it trusts the flag: pass a computed value, never a literal `True` (argus-ci `admin-fail-open` flags one). A local `serve` needs no setup |
| Suite file unusable | `503`, even with `open_without_token` | See section 3: it may hold the token |
| A container's bind | `open_without_token` may be a callable, read per request: `lambda: published_on_loopback(host)`. It opens a port published on `127.0.0.1`, which other containers on the same network still reach | The process listens on `0.0.0.0` inside, so its own bind says nothing. A route that must stay closed to those containers uses `bearer` or `consumer_bearer` |
| Callers with a named token | `consumers=` accepts them wherever the service token is required | A request has one `Authorization` header, so a caller of a `consumer_bearer` route could not also send the service token |
| Where it applies | One app-wide dependency, not a per-route one | A route added later is covered without being named |
| The variable | `ARGUS_<PEER>_API_TOKEN`, through `settings` on every request | One suite-file line reaches the server and every caller; rotation needs no restart |
| Callers | `peer_token` reads the caller's own (legacy) names first; `peer_auth_headers` drops the token over plain http to a host neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`, with a warning | As `RemoteBackend` and the broker client do; the value is never logged |

### 3b. Fixing a suite file a service can't use

The service's log names the file, its owner, group and mode, and this service's uid and groups. It gives a command only
when the service owns the file and no other group is involved, or when an empty directory is in the file's place.
Otherwise the right fix depends on who else uses the file. Pick the layout below that the host should have. If others
could write the file, check its values first.

#### Each user has its own file

- **Use it when** the services that need the file all run as one user on the host, or each user should have its own values.
- **Do**, as that user: `python -m argus_cortex.settings --init`, then fill the file in. A file that is already there and
  belongs to that user: `chmod 600 <file>`. For a path other than `~/.config/argus/suite.env`, set `ARGUS_ENV_FILE` in the
  service's environment and restart it.
- **Locks out** every other user and group, containers that run as another uid included.

#### One file for the host and its containers

- **Use it when** containers, or services of several users, share the values. The file is `/etc/argus/suite.env`, owned by
  root, group `argus`, mode 640, and `argus` is gid 8120.
- **Locks out** the file's present owner and group, until each is given the group as in step 3.

1. Look at the group: `getent group argus 8120`.
   - It prints nothing: `sudo groupadd --gid 8120 argus`.
   - It prints `argus` with another gid: services on the host can read the file through it, but containers can't.
     `sudo groupmod --gid 8120 argus` changes it. That takes every other file with the old gid from the group until you
     `chgrp argus` it, and every service in the group needs a restart.
   - It prints gid 8120 under another name: use that name in place of `argus` in step 3, and `8120` in step 2.
2. Set the file: `sudo chown root:argus /etc/argus/suite.env && sudo chmod 640 /etc/argus/suite.env`. To move your own file
   there first, follow `python -m argus_cortex.settings --container`.
3. Give each service the group:
   - on the host, `sudo usermod -aG argus <user>`, then restart the service, after a new login if it runs in a user's
     session. A service that runs as a bare uid is started with gid 8120;
   - in a container, mount the directory `/etc/argus` and add `group_add: ["8120"]` in the compose file, then recreate it.

#### Rootless Docker or remapped user ids

- **Use it when** the log shows an owner the host doesn't have for the file, usually 65534. Changing the owner or group
  can't help there.
- **Do:** pass the values with compose's `env_file:` and recreate the container. It locks out nobody.

#### Other causes

- **`ARGUS_ENV_FILE` names a file that doesn't exist**, or a symbolic link leads to nothing: create the file, or correct the
  variable, the link or the mount. In a container, a link that points outside the mounted directory leads to nothing. If the
  service uses no suite file, set `ARGUS_ENV_FILE=off`.
- **The owner and mode already fit** and the file still can't be opened: an ACL, SELinux or AppArmor forbids it.
- **A compose file mounts the file by itself:** the container keeps the old file when it is replaced, as most editors do, so
  recreate the container. When the file is missing, Docker makes an empty directory: remove it on the host with `rmdir`,
  create the file, recreate the container. Mounting the directory `/etc/argus` avoids both.
- **A symbolic link further up is broken**, such as `~/.config` itself: that counts as no suite file, so nothing is refused
  and nothing is logged. Only a broken link at the file or at its own directory is taken as a file that should be there.
- **The service uses no suite file** and can't enter the directory where one would be: set `ARGUS_ENV_FILE=off`.

The service reads the token again on the next request. Other settings in the file that are read at startup, or through
`settings.apply()`, need a restart.

To check before you start a service, run `python -m argus_cortex.settings` as the service's user, or inside the container.
It fails for a file that would close a route. On the host, `python -m argus_cortex.settings --as <uid>:<gid>[,<gid>...]`
checks the owner, group and mode for a container, but doesn't read the content.

### 3c. A protection switch stays on when the suite file can't answer ([ADR-0026](adr/0026-a-protection-switch-is-on-while-the-suite-file-is-unusable.md))

Declare a switch whose *on* value protects something, such as read-only or "require consent", with `protects=True`, and
read it with `env_flag(SETTING)` or `SETTING.get()`:

```python
READ_ONLY = Setting(service_env("lens", "READ_ONLY"), "1 refuses every write.", protects=True)
```

| The environment | The suite file | The switch |
|---|---|---|
| sets it itself, to on or off | any | as the environment says |
| doesn't set it | none, or `ARGUS_ENV_FILE=off` | its default |
| doesn't set it | readable, with no damaged line that names the switch | as the file says, else its default |
| doesn't set it | unusable (section 3), holding NUL bytes, or with a damaged line that names the switch or an old name of it | **on**, with an error in the log |

- In the last row it is on even if another line says off, or `settings.apply()` copied an off from the file earlier. A
  token differs: there a good line stays in force.
- A child process sees what its parent copied with `apply()` as its own environment, so there an off stands.
- The log names the switch, the file, what is wrong and how to fix it, at most every five minutes. After the fix, restart
  a service that reads the switch at startup.
- Mark no opt-in (`ALLOW_DELETE`, `DEVMODE`): those are closed when unset already, and the mark would turn them on.
- vramstoker's `VRAMSTOKER_REPORT_ONLY` must not be marked. On, it stops the broker enforcing its limits, and a broker has
  to keep doing that when its file is unusable.
- A compose file that passes `${NAME:-0}` sets the switch to off in the environment, so neither the suite file nor this
  rule reaches it. Pass `${NAME:-}`.

## 4. `argus_cortex.limits`: client input can't exhaust memory

```python
await read_body(request, max_bytes) -> bytes
await read_upload(upload, max_bytes) -> bytes
read_response(resp, max_bytes, *, deadline=120.0) -> bytes   # urlopen's answer; not async
decode_base64(data, max_bytes) -> bytes
open_image(data, *, max_pixels=40_000_000, max_bytes=None, formats=None) -> PIL.Image.Image
TooLarge(ValueError), BadInput(ValueError)
```

| Question | Decision | Why |
|---|---|---|
| `Content-Length` | Over the cap: refused before reading. Absent (chunked): allowed, but counted while streaming | Rejecting chunked uploads breaks real clients; counting is the real guard |
| Malformed `Content-Length` | Refused | It means a broken or hostile client |
| Multipart uploads | `read_upload` reads in chunks and stops at the cap | `UploadFile.read()` reads everything; no server caps it today |
| Another service's answer | `read_response` counts it as it arrives and bounds the whole read with `deadline=` (default `120.0`s, matching `net.fetch`; pass `None` to disable) | `resp.read()` trusts the peer for the size, and a socket timeout bounds one read, not the exchange |
| Base64 | The encoded length is checked **before** decoding | Decoding first allocates the whole thing |
| Images | The pixel count is checked from the header before `load()`. Only JPEG, PNG and WEBP are tried unless the caller passes `formats=`; EPS never | Pillow's global default is a warning threshold, not a limit; every other plugin is parser attack surface, and EPS runs Ghostscript |
| Status | `TooLarge` → 413, `BadInput` (bad length, invalid base64, not an image) → 400 at the edge | 413 is the standard code, and clients can tell it from a validation error |

## Adoption

Each helper ships with a libcst codemod that rewrites the common local shapes to the helper.
The codemods run as packs per repo (the ai-code-auditor flow), and each migrated repo deletes
its local copy. A helper counts as adopted once two repos use it with the matching argus-ci suite
rule active.
