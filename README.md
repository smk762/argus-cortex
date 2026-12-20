<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/smk762/argus-cortex/dev/brand/packages/cortex/argus-cortex-lockup-dark.svg">
    <img alt="argus-cortex" src="https://raw.githubusercontent.com/smk762/argus-cortex/dev/brand/packages/cortex/argus-cortex-lockup-light.svg" height="52">
  </picture>
</h1>

Shared foundation for the Argus suite: taxonomy, versioned wire-schema tooling, and the local/remote AI backend contract.

[![dragonhound.dev](https://img.shields.io/badge/dragonhound.dev-argus--cortex-1d5f74)](https://dragonhound.dev/packages/cortex/)
[![Docs](https://img.shields.io/badge/docs-docs.dragonhound.dev-2a4a7a)](https://docs.dragonhound.dev/packages/cortex/)

Part of the Argus suite; [SUITE.md](https://github.com/smk762/argus-cortex/blob/dev/SUITE.md) lists every repo, what it owns, and how they fit together. This is the library the stages import so the code they *share* — the target taxonomy, the wire-schema versioning discipline, and the way they call local or hosted models — lives in one place instead of being copy-pasted per repo.

## What's here

- **`argus_cortex.taxonomy`** — `TargetProfile` / `TargetStyle` / `TargetCategory` / `Modality` / `SpeechCategory`, the "moat" types every stage inherits verbatim. `modality` defaults to `image`, so a profile without it reads as before; a `speech` profile takes a `SpeechCategory` (`voice`, `accent`, `language`, `speaking_style`; default `voice`), its `target_backend` names a TTS family (`qwen3-tts`, `xtts-v2`; default `None`) and `target_style` is ignored. A category of the other modality is refused. `taxonomy_schema()` renders them into the committed `taxonomy-schema.json` (`make schema` regenerates it; a test fails when it is stale), so non-Python clients generate their types instead of copying the literals.
- **`argus_cortex.provenance`**: `Provenance` / `ProvenanceKind`, where a face, voice or image came from (the shape argus-mask#19 defined). `personal` needs only a `source` and is never `cleared`; `stock`, `synthetic` and `consented` are cleared, each states its licence, and `consented` also names its `subject` and the `release_sha256` of the signed release (never the document). A `consented` `subject` is the name as the release gives it or the opaque subject ref `consent:<release_sha256>`, which names no one (a ref for any other release is refused); `pseudonymise(provenance)` returns a consented provenance with its subject swapped for the ref, for anything that leaves the record holder (manifests, exports, logs). `curated` is reserved and not cleared. Strict: unknown fields and a blank `source` are refused, `licence` is read as `license`, and a stored `cleared` is recomputed. A `synthetic` or `personal` source may name its `generator` (`model`, `model_sha256`, `seed`, `prompt`; optional, refused on other kinds). `provenance_schema()` renders the committed `provenance-schema.json` (`make schema`; a test fails when it is stale).
- **`argus_cortex.consent`**: a real person's likeness release, as argus-mask#26 defined it. `ConsentRecord` is keyed by the `release_sha256` a `consented` `Provenance` names, and holds the subject, who collected it, signing and expiry dates (expiry must be stated, `null` for none), the age check (who and when, never the ID), the `face`/`voice` opt-ins, voice `deliveries`, `uses` (`avatar`, `video`, `speech`, `training`; training is off unless listed), sha256s of the reference images and recordings, revocation terms and any `revocation`. `consent_valid(record, use=, likeness=, at=, delivery=)` returns a `ConsentVerdict` (`ok`, `reason`, `detail`), checking in order `revoked`, `not-yet-signed`, `expired`, `likeness-not-covered`, `use-not-covered`, `delivery-not-covered`; `at` must be timezone-aware and dates compare as UTC days, so the check never reads the clock. `consent_matches(record, provenance)` checks the record is the release and subject a provenance names; the subject may be the record's name or `subject_ref(record)` (`consent:<release_sha256>`). A record names a person, so services return only verdicts, never records. `consent_schema()` renders the committed `consent-schema.json`.
- **`argus_cortex.wire`** — the versioned wire-schema toolkit: `check_version()` (major-compatibility gate), `make_versioned_base()` (a Pydantic base that stamps + checks a version field like `proof_version` / `manifest_version`; `version_check()` is its validator, for writing that base as a class a type checker can read), and `wire_schema()` / `render_schema()` for the committed-schema `schema --check` CLI pattern.
- **`argus_cortex.pose_wire`**: argus-puppet's body-pose contract, for every package that reads its replies or sends it a request. `PoseResult` (one image's people: 133 COCO-WholeBody `(x, y, score)` keypoints each, bbox `[x, y, w, h]`, part scores, optional stance/arms/facing `labels`, the `primary` index and the estimator's pinned models), `PoseSetStats` (`POST /stats`: diversity, clusters, coverage, why images are unusable), `PoseSetComparison` (`POST /compare`: close matches against a training set's own baseline), `PoseLibrary`, `PoseAdherence`, `Health`, `ScanSummary`, and the request bodies (`StatsRequest`, `CompareRequest`, `RenderRequest` with a `BarePose`, `AdherenceRequest`). Top-level documents carry `puppet_version` (`PUPPET_VERSION`) and refuse another major; unknown fields are ignored, so a 1.x reader takes a later 1.y. `NUM_KEYPOINTS`, `POSE_LAYOUT`, `POSE_PARTS`, `MAX_PEOPLE`, `UNUSABLE_REASONS` and the `MetricParams` defaults are the layout's constants. Pydantic only; `keypoints_array()`, `PersonPose.from_array()` and `BarePose.people()` import numpy when called. `pose_schema()` renders the committed `puppet-wire-schema.json` (`make schema`; drift-tested). argus-puppet owns the meaning of every field.
- **`argus_cortex.backends`** — the AI-backend contract generalised from argus-lens: `Backend` / `LocalBackend` / `RemoteBackend` (point at a hosted service by `base_url`, `host`/`port`, or a known `RemoteProvider`), plus `with_retries()` and `resolve_device()`. Each call (`post_json`, `post_bytes`, `get_json`) takes `base_url=` to reach the node a GPU lease names (`lease.base_url`), which works without a configured `base_url` too; the configured server's credentials are not sent to another origin. Nor are they sent over plain `http://` to a host that is not loopback (an IP literal or `localhost` itself; a `*.localhost` name is not trusted, since nothing is resolved): list a LAN host that takes a key (a keyed Ollama by IP) in the suite-wide `ARGUS_PLAIN_HTTP_KEY_HOSTS` (comma-separated `host`, `host:port` or `http://host[:port]`, as `net`'s allow-list; an `https://` entry is inert there), or the key is dropped with a warning naming that variable. httpx lives behind the `[remote]` extra. argus-scout calls its models through `RemoteBackend`. Lens, mint and darkroom still use their own HTTP clients; moving them onto it is tracked in argus-lens#172, argus-mint#91 and argus-darkroom#89.
- **`argus_cortex.server`** — shared write-guard + env-flag scaffolding for the suite's FastAPI micro-servers: `WriteGuard` (a pure-ASGI method-gate that never buffers streaming responses), the `constant_refuse()` / `cross_site_refuse()` predicates (read-only/replay mode and cross-site-write protection are two configs of the one guard; a same-host write is trusted only for an IP literal, `localhost` or a name in `trusted_hosts`, so DNS rebinding cannot pass it), `HostGuard` (every HTTP request, reads included, needs that same `Host`: an IP literal, `localhost`, or a listed name; a caller that reaches the service by a DNS name lists it), the `UNSAFE_METHODS` / `TRUTHY` / `FALSY` constants, and `env_flag()` (refuses a mistyped protection flag instead of treating it as off; it takes a variable name or a declared `Setting`, whose old names are read too). **Bind and service token** ([ADR-0012](docs/adr/0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md)): a service binds `DEFAULT_BIND` (`127.0.0.1`) unless told otherwise (an image binds `0.0.0.0` inside and compose publishes on `${<SVC>_BIND:-127.0.0.1}`), and puts `api_token(env_var, open_without_token=is_loopback_host(bind), exempt_paths=("/admin/unload",))` on the app as one dependency (`FastAPI(dependencies=[Depends(...)])`). Reads (`GET`, `HEAD`, `OPTIONS`) and the exempt route **templates** pass; anything else, a WebSocket included, needs `Authorization: Bearer <token>` (`401` when missing or wrong). Once the token is set it is required on loopback too, which is what closes a service behind a same-host proxy; with none set it is `503` unless `open_without_token`, which only a loopback-bound service passes. The default is closed. The token is `ARGUS_<SERVICE>_API_TOKEN` (`peers.peer_token_env`), read through `settings` on every request; pass a declared `Setting` to keep an old name as an alias. `api_token_required(env_var, open_without_token)` is what `/health` reports. `is_loopback_host()` (`localhost`, `127.0.0.0/8`, `::1`, bracketed or not; nothing resolved) is `net`'s. Starlette lives behind the `[server]` extra.
- **`argus_cortex.fs`**: paths from outside stay under their root (the paved road for path traversal; design in [`docs/paved-roads.md`](docs/paved-roads.md)). `safe_join(root, user_path)` returns the **resolved** path only when it is under `root`, so a symlink out is caught and what was checked is what gets used; the root itself and absolute input are opt-in (`allow_root`, `allow_absolute`), and empty input, NUL and `\` are refused. `safe_name()` checks one id or slug with `fullmatch` (starts alphanumeric, so never `.`/`..`, and no trailing newline). `safe_basename()` keeps the last component of an upload filename across `/` and `\`. All refuse with `PathRefused` (a `ValueError`); `is_within()` is the boolean check for a path, and `is_safe_name()` is the boolean check for one segment. `fsync_dir()` best-effort fsyncs a directory (a no-op when that platform cannot). `write_atomic()` writes bytes or text via a same-directory temporary file, fsync, and `os.replace`, then fsyncs the directory, so a crash leaves the previous file or the new one. Stdlib only.
- **`argus_cortex.net`**: outbound fetches of URLs from outside that can't be steered at the inside (the paved road for SSRF). `fetch()` / `afetch()` resolve the host once and require **every** address to be global (IPv4 inside IPv6 forms unwrapped), pin the connection to the checked address (Host header and SNI kept, so DNS rebinding can't swap it), follow GET/HEAD redirects by hand re-checking each hop, cap the body and the whole fetch's time, ignore proxy env vars, and refuse userinfo. `allow_hosts` (`host`, `host:port`, or `scheme://host[:port]` for that exact origin, so a redirect that changes the scheme must pass the public-address rule) admits internal services by name, still pinned; a malformed scheme entry matches nothing. Returns a `Reply`; refusals raise `UrlRefused`. httpx behind `[remote]`.
- **`argus_cortex.auth`**: `bearer("ARGUS_ADMIN_TOKEN")`, a FastAPI/Starlette dependency for admin routes that **fails closed**: unset token → `503` unless the route says `open_when_unset=True` (warned once); `Authorization: Bearer` with a case-insensitive scheme, compared with `hmac.compare_digest` on bytes; `401` + `WWW-Authenticate: Bearer` otherwise. `check_bearer()` is the core. The variable may be a declared `settings.Setting`, so its old names are read as aliases. Starlette behind `[server]`.
- **`argus_cortex.settings`**: one owner-only **suite file** for what every Argus service on a host shares, so the broker URL and token, the detector URLs and the store credentials are written once instead of once per repo. `get(name)` reads the process environment, then the file (`ARGUS_ENV_FILE`, else `~/.config/argus/suite.env`, else `/etc/argus/suite.env`; `off` disables it), so a service's own setting always wins and a blank value (compose's `${NAME:-}`) falls through. Everything cortex reads itself goes through it (`gpu.coordinator_from_env()`, `StoreConfig.from_env()`, `auth.bearer()`, `server.env_flag()`, `peers`), so a service picks the file up when it bumps cortex, with no code change. `apply()` copies the file's values into `os.environ` for code that reads the environment directly (a service's own settings, `HF_TOKEN`); it never sets a variable that starts code in a child process or redirects its HTTPS (`PATH`, `LD_*`, `DYLD_*`, `PYTHON*`, `NODE_OPTIONS`, `GIT_*`, the `*_PROXY` and CA-bundle variables). The file is read only if it belongs to this user or root, nobody else can write it, no other user can read it, and only a root-owned file is readable by its group (`root:argus` 640, [ADR-0011](docs/adr/0011-refuse-a-suite-file-other-users-can-read-root-owned-too.md)): a refused, missing or unreadable file is a warning and no settings, never a crash. It is re-read when it changes, so rotating a token needs no restart. Values are literal (`NAME=value`, no interpolation) and are never logged. `python -m argus_cortex.settings` shows which file is in use and which variables it sets (names only); `--init` creates one with mode 600. **In a container** the file is `/etc/argus/suite.env`, owned by root with group `argus` (gid 8120, `SUITE_GID`) and mode 640: mount the directory `/etc/argus` read-only and set `group_add: ["8120"]`. That one file works for an image that runs as root, for one that does not, and for a host user in the group, and no other local user can read it; bind-mounting your own mode-600 file works for neither kind of image. Mount the directory, not the file, so a replaced file reaches a running container and a host with no file still starts; every container that mounts it then sees every file in `/etc/argus`, so keep only `suite.env` there, and since every argus container reads every value in it, put in it only values every argus container may hold (a fine-grained, read-only `HF_TOKEN`; a secret one service needs goes in that service's own environment). The first time a process reads `/etc/argus/suite.env` it lists the directory once and logs one warning naming anything else there, hidden and temporary files included, by name only; a directory it cannot list is skipped ([ADR-0013](docs/adr/0013-etc-argus-holds-only-what-every-argus-container-may-read.md)). `--container` prints the host steps and the compose lines, and `--as UID[:GID,...]` says whether a container's user would read the file and names any other file beside it ([ADR-0009](docs/adr/0009-containers-read-a-root-owned-group-readable-suite-file.md)). **Declared settings** ([ADR-0010](docs/adr/0010-name-service-variables-argus-service-and-declare-them.md)): a service lists what it reads as `Setting` values (name, help, default or example, `secret`, `section`, old names as `aliases`) and reads each with `Setting.get()`, which tries the name, then each alias, then the default; a value found under an old name logs a deprecation warning once, naming the variables, never the value. `server.env_flag()`, `settings.get_int()`, `server.api_token()` and `auth.bearer()` take a `Setting` as well as a name, so a renamed flag, number or token keeps its aliases. A service's own variable is `ARGUS_<SERVICE>_<NAME>`: `service_env("lens", "CORS_ORIGINS")` → `ARGUS_LENS_CORS_ORIGINS`. `python -m argus_cortex.settings --env-example argus_lens.config:SETTINGS` writes `.env.example` from that list (`render_env_example`, `sync_env_example`), every line commented out so copying it to `.env` changes nothing (a default written there would hide the suite file's value), a secret's line left blank; `--check` fails when the committed file is stale, as `schema --check` does. Stdlib only.
- **`argus_cortex.peers`**: where a service finds another one. `peer_url("nudenet", "ARGUS_CURATOR_NUDENET_URL")` returns the stage's own variable if set, else the suite-wide `ARGUS_NUDENET_URL` (`peer_env(name)`: `ARGUS_<PEER>_URL`), else `default`, each read through `settings`; `resolve_peer()` also says which variable it came from. One NudeNet server is then configured once for curator, darkroom and proof, and each stage's old variable keeps working. Blank is unset; `off` stops the lookup, so one service can opt out of a suite-wide peer. A value that is not an absolute `http(s)` URL with a host raises `PeerRefused`, naming the variable and never the value: skipping it would read as "not configured" and turn a guard off on a typo. `None` means not configured, and whether that is acceptable stays the caller's rule. **Discovery** is opt-in: `peer_url(..., discover=True)` asks the suite's directory, argus-iris, for `GET /directory/<peer>` after the variables and before the default. iris builds the directory from containers labelled `argus.peer`, so the URL is a node agent's host and the container's published port, never a host anyone supplied. It is asked only when both `ARGUS_GPU_BROKER_URL` and `ARGUS_GPU_BROKER_TOKEN` are set, and the URL is https, loopback or in `ARGUS_PLAIN_HTTP_KEY_HOSTS` (the token is never sent in cleartext), because the answer decides where work (a moderation check) is sent; the token goes to that host only, and redirects are not followed. An answer is cached for 60 s and a miss for 15 s, and a lookup blocks for at most 2 s: on an event loop use `apeer_url()` / `aresolve_peer()`. A directory that is down, refuses the token or lists nothing is "not found", never an error, and an entry with credentials in its URL is skipped. **A peer found once stays found** for the life of the process: if a later lookup fails, the last URL is kept, so a guard does not read as "not configured" because the directory blinked, and a peer that has really gone fails its calls instead. A discovered `Peer` has `source == "broker"`. **A peer's service token** ([ADR-0012](docs/adr/0012-services-bind-loopback-by-default-write-routes-need-a-service-token-off-loopback.md)): `peer_token("lens", "ARGUS_MINT_LENS_TOKEN", "LENS_API_TOKEN")` reads the caller's own names in order, then the suite-wide `ARGUS_<PEER>_API_TOKEN` (`peer_token_env(name)`, the variable the peer's `server.api_token` checks), through `settings`; blank is unset, and the value is never logged. `peer_auth_headers(name, url, *env)` returns the `Authorization` header, or `{}` when there is no token or *url* is plain `http://` to a host that is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS` (then a warning names the host and that variable, once). The reply is `service.PeerLookup` (`directory_version` 1.0, committed as `service-directory-schema.json`): `peer` and `urls`, each a `DirectoryEntry` (`peer`, `origin`, `service`, `node`, `container`, `running`, `url`, `reason`, `health_path`, and `health`, an `EntryHealth` with what the directory last read). Stdlib only without discovery; discovery needs httpx (`[remote]`).
- **`argus_cortex.service`**: what a service says about itself, one `GET /health` shape for the suite. `ServiceHealth` (`service_version` 1.1, committed as `service-health-schema.json`) carries `service` (the package), `version`, `status`, `started_at`, `wire` (the wire contracts it speaks and their versions), `capabilities`, `checks` (a `DependencyCheck` per dependency: `ok`, `detail`, `latency_ms`, `required`), `read_only`, `build` and `peer`. `status` is `ok` (every required check passes), `degraded` (it answers, but a required check failed) or `starting`; there is no `down`, since a process that answers is not down. It allows extra fields and shares no field name with `ResidentHealth`, so a GPU resident serves one body that is both. `install_health(app, service=..., wire=, capabilities=, checks=, informational=, readiness=, extra=, read_only=)` serves it on a Starlette or FastAPI app: `200` for `ok` and `degraded`, `503` for `starting`, so a container healthcheck can use it and a failed dependency does not restart the service. Checks are sync or async callables, cached for `check_ttl_s` (10 s) and bounded by `check_timeout_s` (2 s); a sync one runs in a worker thread, at most one at a time per check (while a hung one still blocks, a refresh reports `timeout` rather than taking another thread), and while one is being refreshed other requests get its last result. `GET /health?checks=0` runs no checks: use it for container healthchecks and for one service's check on another, so two services that check each other cannot wait on each other. `extra` adds the service's own fields (a resident's `model_state`, `busy`, `idle_s`, `gpu`) and can never replace one of the contract's. The route is unauthenticated, so nothing private goes in it: a check that raises reports the exception's type only, and `user:password@` in a `detail` is removed. `version` defaults to the installed package version; `build` and `peer` default to `ARGUS_BUILD` (baked into the image) and `ARGUS_PEER` in the process's own environment, never the suite file. `build_info_text()` renders the `argus_build_info{service,version,service_version[,build]} 1` gauge with no metrics library, `metrics_route()` serves just that at `/metrics`, and `build_info_collector()` is the same gauge for a service that already uses `prometheus-client` (`[metrics]`). **Discovery labels**: a service's compose file labels its container `argus.peer` (required: the name callers ask for, as in `peers`), and optionally `argus.service`, `argus.health` and `argus.port` (`PEER_LABEL` and the others); argus-iris's agents read them, because a process does not know its own host or published port. Models need pydantic only; the routes need `[server]`. `capabilities` is a list of names, or (1.1) a map of every capability to whether it is on, for a service whose clients already read one; `capability_names` gives the names that are on either way.
- **`argus_cortex.embeddings`**: the suite's embedding spaces, so a stored vector names the model that made it. `EMBEDDING_SPACES` maps a short stable name to an `EmbeddingSpace`: Hugging Face repo, pinned revision, dimension, licence, `inputs` (`image`, `text`) and whether its vectors are L2-normalised. Registered: `openai-clip-vit-l-14` (quarry's PD12M space; lens's caption embeddings), `openai-clip-vit-b-16` (lens's RAM++ packs, proof's CLIPScore), `openai-clip-vit-b-32` (lens's eval metric) and `datacomp-xl-vit-l-14` (curator). `embedding_space(name)` raises `UnknownEmbeddingSpace` (a `KeyError`) for anything else, a repo id included; `check_vector(space, vector)` raises `EmbeddingMismatch` for the wrong length, a NaN, or a normalised space's vector that isn't unit length; `comparable(a, b)` says whether two stored names are the same space (two models can share a dimension, so a length check can't). Store the name beside every vector, never a model string. Names and facts only: it loads no model, and is stdlib only. An entry is never changed, since vectors are stored under its name; a new model or revision is a new name.
- **`argus_cortex.tracing`** (experimental, #241): OpenTelemetry spans for model calls and GPU leases, off unless configured. `setup(service)` at startup exports over OTLP/HTTP to `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` (or `OTEL_EXPORTER_OTLP_ENDPOINT`), with `OTEL_EXPORTER_OTLP_HEADERS`, all read through `settings`; `ARGUS_TRACING=off` turns it off. Every `RemoteBackend` call is then a CLIENT span (method, path, host, port, status, attempts; never the full URL or a body) that sends `traceparent` to servers the suite runs, not to a hosted provider. With tracing on, `gpu.coordinator_from_env()` returns a `TracedCoordinator`: each lease is a `gpu.lease` span with a `gpu.lease.wait` child, and the body's calls sit beside the wait. A stage wraps its own generate call in `model_call(operation, model=, provider=)` for the GenAI attributes and `call.usage(input_tokens=, output_tokens=)` (semconv pinned at `GENAI_SEMCONV`). Metadata only: no prompts, completions, images or subject names. Spans leave on a batch thread, so a down collector never slows a call. Needs `[otel]`; without it every call is a no-op.
- **`argus_cortex.suite_links`**: where to send a reader for each package: `link_for("argus-echo")` returns its docs page, else PyPI, else its demo, else GitHub (`PRECEDENCE`). `PACKAGES` holds every link a package has (`PackageLinks`: `docs`, `pypi`, `demo`, `github`); `suite_links_json()` renders the committed `suite-links.json` (`make schema`; a test fails when it is stale) for non-Python readers such as dragonhound.dev. When a docs page ships, set its `docs` here. A private repo has no entry until it is public. Stdlib only.
- **`argus_cortex.limits`**: bounded reads of client input. `read_body(request, max_bytes)` (declared length checked first, chunked bodies counted), `read_upload(upload, max_bytes)` (reads in chunks, stops at the cap), `decode_base64(data, max_bytes)` (encoded length checked before decoding; data URIs accepted), `open_image(data, max_pixels=, formats=)` (pixel count from the header before any decode; JPEG/PNG/WEBP unless `formats=` opts in to more, never EPS), `open_audio(data, max_seconds=60, max_channels=2, allowed_rates=None, max_bytes=None, mono=False)` → `Audio(samples, sample_rate)` (WAV/FLAC sniffed from the magic bytes; channels, rate and duration from the header before any decode, then decoding stops at the cap whatever the header claimed; float32 `(frames, channels)`; needs `[audio]`). `TooLarge` (→ 413) / `BadInput` (→ 400).
- **`argus_cortex.xmp`** — the suite's one XMP sidecar implementation (hoisted from argus-lens): `write_xmp()` / `read_xmp()` / `merge_xmp()` / `parse_xmp()` over an `XmpData` model covering `dc` (keywords, description), `xmp` (Rating, Label), `lr` (hierarchical keywords), `Iptc4xmpExt` (PersonInImage), `mwg-rs` face/pet regions, and `argus:ContentRating`. Writes **merge**: each property you set replaces that property (latest write wins), everything else in the sidecar — Lightroom develop settings, GPS, another stage's fields — is preserved. `None` leaves a property alone, an empty value removes it. Writes are atomic; an unparseable existing sidecar raises `XmpError` instead of being clobbered. Stdlib + pydantic only.
- **`argus_cortex.moderation`** — the suite's content-moderation clients, over HTTP to servers the deployer runs (nothing here imports a detector): `NudeNetClient` (a NudeNet server's `/infer` → `NsfwResult`: detections, per-class maxima, and an **exposed score**; `rate_content()` reads one as the suite's content rating, `safe`, `suggestive` or `explicit`; `info()` → `NudeNetInfo`, the model the server runs. Use a **640m** server: the upstream image bundles 320n, which scores differently, so a threshold tuned on one does not carry to the other) `SingGuardClient` (a SingGuard server's `/api/guard/check` → `GuardResult`: verdict, the policy rules that fired, explanation; optional custom policy text) and `OcrClient` (argus-retina's OCR image, `ghcr.io/smk762/argus-retina-ocr`: `read()` → `OcrResult`, the lines of text in reading order with score and box, and `read(..., priority="batch")` sends the caller's work class as `X-Argus-Priority` for a server that ranks reads by it (retina's OCR server does not yet); `transcript()` joins them, and `contains(phrase)` checks a claimed name or quote with `normalize_text`, ignoring case, spaces and punctuation, since OCR runs words together; `info()` → `OcrInfo`, the models and score floor). The OCR client reads and decides nothing: whether a claim fails is the caller's call, and a failed read raises `OcrCheckFailed` rather than returning no text. `DEFAULT_EXPOSED_LABELS` is the suite's **one definition of nudity**: the five exposed buttocks/breast/genitalia/anus classes — faces, covered parts, and bare feet, belly, armpits or male chest never count. Stdlib + pydantic; Pillow (for SingGuard's downscaling of large images, on by default) is behind `[images]`: without it `SingGuardClient(...)` raises `ModerationConfigError` at construction unless given `downscale=False`. A `user:password@` in a URL is sent as HTTP Basic auth, but not over plain `http://` to a host that is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS` (the rule `backends` follows): there it is dropped, with one warning naming that variable. URLs are passed in, never read from the environment here: each stage owns its config, and finds the URL with `argus_cortex.peers`. **Your own detector client** uses the same HTTP path, `argus_cortex.moderation.transport`: `service_url`, `multipart_image`, `post_json` / `get_json` / `request_json` (each failure raised as your `CheckFailed` subclass), `is_number`, and `unreachable()` for a pre-flight check. NudeNet itself is AGPL-3.0, which is why it stays behind an HTTP boundary.
- **`argus_cortex.gpu`**: GPU tenancy, generalised from argus-lens. `coordinator_from_env()` returns a coordinator whose `lease(caller=, min_vram_mb=)` holds a GPU slot for a block of work. `none` (the default) grants every lease at once. `lease` takes an exclusive `flock` that every argus process on the host shares (one lock for the host, not per GPU), then waits until `free_vram_mb()` (NVML, behind `[gpu]`) reports `min_vram_mb` free across *every* process on the card, ComfyUI and Ollama included, which never take the lock. It raises `GpuLeaseTimeout` after `ARGUS_GPU_LEASE_TIMEOUT_S` (300 s). The VRAM check is a snapshot, not a reservation, and a probe that cannot run lets the lease through. The lock lives in `/run/argus-gpu` (`root:argus`, mode `3770`, made at boot by the tmpfiles.d line `d /run/argus-gpu 3770 root argus -`), which every GPU container mounts at the same path with `ARGUS_GPU_LEASE_PATH=/run/argus-gpu/argus-gpu.lock` and `group_add: ["8120"]`; the lock file is `0660`, never world-writable. Without `ARGUS_GPU_LEASE_PATH` the lock is in `/run/argus-gpu` when it exists, else `$XDG_RUNTIME_DIR/argus-gpu.lock` or `<tempdir>/argus-gpu-<uid>.lock` (per-user; not a fixed name in a shared tempdir). Nothing ends a lease but its holder: the holder records who it is in the lock file, a waiter that times out names it and how long it has held the lock, and `ARGUS_GPU_LEASE_MAX_HOLD_S` (unset: no cap) makes the holder warn past a soft cap; `GpuLease.held_s` and `past_max_hold()` let batch work stop at a safe boundary. [`docs/gpu.md`](docs/gpu.md) has the host steps, the move from `/tmp/argus-gpu` and the hold behaviour ([ADR-0014](docs/adr/0014-gpu-lock-in-a-group-directory-observed-with-a-soft-cap.md)). `ARGUS_GPU_DEVICE` (default `0`; an invalid value warns and falls back to `0`) picks which card NVML probes for free VRAM; the lock stays host-wide.
  - **Caller helpers.** `Footprint` is the size a stage declares for one kind of work (`kind`, optional `target`, keyword-only `vram_mb`, `model_mb=0`, `preemptible=True`): `Footprint("bake", "comfyui", vram_mb=12000, model_mb=9000)`, `Footprint("score", "in-process", vram_mb=2500, model_mb=0, preemptible=False)` and `Footprint("generate", vram_mb=9000, model_mb=6500)`. `LEASE_ERRORS` is `(GpuLeaseRefused, GpuLeaseTimeout, BrokerError)` and `lease_failure(exc)` is the message a stage records for one of them. `BrokerError` here is `gpu_broker.BrokerError`. `coordinator_from_env()` is how a stage obtains its coordinator.
  - **Broker.** `ARGUS_GPU_COORDINATOR=broker` asks the suite's GPU broker, argus-iris, at `ARGUS_GPU_BROKER_URL` (bearer `ARGUS_GPU_BROKER_TOKEN`, optional) instead. With `ARGUS_GPU_COORDINATOR` unset, setting `ARGUS_GPU_BROKER_URL` alone selects the broker, so a URL and a token are all a service needs. The broker places the lease on one of the suite's GPU nodes, queues it by priority, holds a real VRAM reservation, and evicts idle models to make room. `lease()` now also takes optional `priority` (`realtime`/`interactive`/`batch`/`background`), `target` (`comfyui`, `ollama:<model>`, `in-process`), `kind`, `preemptible`, `constraints` (`GpuConstraints`: `node`, `min_cc`, `bf16`) and `model_mb` (the part of `min_vram_mb` that is weights the service keeps loaded after the lease, such as a ComfyUI checkpoint or an Ollama model, so the broker counts them once rather than per lease); the local coordinators ignore them. Every coordinator yields a `GpuLease`: `node` and `base_url` say where the broker placed the work (call that URL; `None` means use your own), `should_yield()` turns true when the broker wants the GPU back (release at the next safe point; nothing is killed), and `report_peak_vram(mb)` feeds the broker's footprint learning, and `report_progress(done, total, stage=...)` puts a progress bar on the broker's dashboard. `alease()` is the async form on every coordinator; the file lease waits in a worker thread. Each lease carries a fresh `request_id`, so the one retry after a lost POST response returns the same lease rather than a second one; if that answer is lost too, one more POST that does not wait finds the queued lease and cancels it before the fallback. A broker lease heartbeats in the background, re-attaches if the broker restarts, and reports its outcome (`ok`/`failed`/`oom`/`cancelled`) on release. **Tokens never cross plain http to a host nobody allowed**: with `ARGUS_GPU_BROKER_TOKEN` set and an `http://` broker URL whose host is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`, nothing is sent and the broker counts as unreachable; without a broker token, registrations go without the service's admin token (the broker then can't unload its models). Either way a warning names the variable. **It fails open**: unreachable or 5xx, and the lease comes from `ARGUS_GPU_BROKER_FALLBACK` (`lease`, the default, or `none`) with `via="fallback"`; a 4xx or an incompatible `lease_version` raises `BrokerError`, a refusal `GpuLeaseRefused`. httpx behind `[remote]`.
  - **Tenant manifests.** Every repo that uses a GPU commits a `gpu-tenant.yaml` (`argus_cortex.gpu_wire.TenantManifest`): its kinds of work with target, declared VRAM, default priority and preemptibility, and the models it keeps resident with keepalive and idle-kill hints. `ARGUS_GPU_TENANT_MANIFEST` points the broker coordinator at it; unset, the first of `./gpu-tenant.yaml` and `/app/gpu-tenant.yaml` (where the suite's images copy it) is used (`gpu.MANIFEST_CANDIDATES`, `find_tenant_manifest()`). It is registered with the broker before the first lease, again every five minutes, and again after the broker was unreachable or forgot a lease (the broker keeps tenants in memory, so a restart loses them); `ARGUS_GPU_TENANT` names the tenant if there is no manifest. A service that keeps models resident registers at startup instead: wrap its lifetime in `gpu.aregistered(coordinator)` (a FastAPI lifespan) or `gpu.registered(coordinator)` (a no-op for `None` and for the local coordinators), which registers in the background, re-registers every five minutes (30 s after a failure), never blocks startup on the broker, and sends `DELETE /tenants/{tenant}` on the way out; `BrokerCoordinator.register()`/`aregister()` and `unregister()`/`aunregister()` do one call each. Every `POST /tenants` carries `X-Argus-Container-Id` (this process's 64-hex container id from `/proc/self/mountinfo` or `/proc/self/cgroup`, `gpu_broker.own_container_id()`; left out outside a container), so the broker can find the node, GPU and published ports through its node agents, and, when a resident in the manifest has `admin_auth`, `X-Argus-Admin-Token`: the token the broker presents to the service's `/admin/*` routes, read from the variable `ARGUS_GPU_ADMIN_TOKEN_ENV` names (default `ARGUS_ADMIN_TOKEN`; empty sends none). Neither goes into the manifest. A resident's optional `port` (`tenant_version` 1.1) is the port it listens on inside its container, for a container that publishes several. `load_tenant_manifest()` reads YAML (behind `[yaml]`) or JSON. The lease wire models and the manifest render the committed `gpu-lease-schema.json` and `gpu-tenant-schema.json` (`make schema`; drift-tested), so non-Python callers and repos validate against those.
  - **Resident replies.** What an argus-http resident's routes return to the broker, committed as `gpu-resident-schema.json`. `GET /health` answers a `ResidentHealth`: top-level `model_state` (`unloaded`, `loading`, `cpu`, `gpu`, `error`), `busy`, `idle_s` (null while busy or unloaded), and an optional `gpu` block of memory only (`free_vram_mb`, `allocated_mb`, `reserved_mb`, `total_mb`). `POST /admin/unload`, `/admin/evict` and `/admin/wake` answer a `ResidentActionReply` (`status`, the `model_state` after the action, and `unloaded`: true when memory was freed). While work runs, an admin route either waits or answers 409 with a `ResidentBusyReply` (`{"status": "busy", "active": n}`): nothing was done, retry after the work finishes. 503 means loading or unavailable. All three allow extra fields, so a service keeps its own.
- **`argus_cortex.store`** — the optional **stateful services layer** (the suite's persistent "memory"). External and opt-in — every store is configured by `CORTEX_*` env vars and no-ops when its URL is unset.
  - **Phase 1 — Postgres lineage store.** Persists the `source_asset → caption → human_edit → dataset_membership → training_run` DAG for LoRA reproducibility, edit capture, and the feedback loop. Backed by a psycopg connection **pool** (concurrent `asyncio.to_thread` calls are safe; a dropped connection is replaced), with a `transaction()` boundary for atomic multi-step writes. `open_lineage_store()` returns a no-op store when `CORTEX_PG_URL` is unset; psycopg lives behind the `[postgres]` extra.
  - **Phase 2 — Qdrant vector store.** Stores image + tag-set embeddings for retrieval-augmented few-shot and near-duplicate curation; put a `caption_id`/`asset_id` in a point's payload and a search hit joins straight back to the lineage. `open_vector_store()` no-ops when `CORTEX_QDRANT_URL` is unset; qdrant-client lives behind the `[qdrant]` extra. cortex stores vectors it's *handed* — computing embeddings is the caller's job. Name the model by its `argus_cortex.embeddings` space: put the registry name in each point's payload under `EMBEDDING_SPACE_FIELD` (`"embedding_space"`), one space per collection.
  - **Phase 3 — MinIO/S3 blob store.** Owns image bytes when cortex can't rely on the filesystem/Immich (exported/selected training images). Blobs are content-addressed on sha256 (`content_key()` == `source_asset.sha256`), so storage, dedup, and lineage join share one identity. `open_blob_store()` no-ops when `CORTEX_S3_ENDPOINT`/`CORTEX_S3_BUCKET` are unset; the `minio` client lives behind the `[s3]` extra.

```python
from argus_cortex.wire import make_versioned_base, render_schema
from argus_cortex.backends import RemoteBackend, RemoteProvider

# per-package versioned base (readable field name kept local, logic shared)
_Versioned = make_versioned_base("proof_version", "1.0", ("1",))


# or the same base as a class, which mypy can read (from argus_cortex.wire import version_check)
class ProofVersioned(BaseModel):
    proof_version: str = "1.0"
    _check_wire_version = version_check("proof_version", ("1",))

# reach a hosted scorer by IP/port, or a known provider
scorer = RemoteBackend.from_host("<LAN_HOST>", 9000, api_key="…")  # real host/IP: local .env; over plain http
# the key is sent only if ARGUS_PLAIN_HTTP_KEY_HOSTS lists that host (or it is loopback)
nim = RemoteBackend.from_provider(RemoteProvider.NVIDIA_NIM, api_key="…")

# call the node a GPU lease names (None, under the fallback coordinator, means the configured URL)
with coordinator.lease(caller="expand", target="ollama:qwen3", min_vram_mb=6000) as lease:
    reply = ollama.post_json("/api/chat", body, base_url=lease.base_url)
```

```python
from argus_cortex.xmp import XmpData, XmpRegion, XmpRegions, write_xmp

# lens writes captions/keywords …
write_xmp("pics/beach.jpg", XmpData(keywords=["beach", "sunset"], description="a beach at sunset"))
# … curator later adds faces + a content rating to the same sidecar; lens's fields survive
write_xmp(
    "pics/beach.jpg",
    XmpData(
        persons=["Ada"],
        regions=XmpRegions(width=4000, height=3000, regions=[XmpRegion(x=0.52, y=0.4, w=0.1, h=0.18, name="Ada")]),
        content_rating="safe",
    ),
)
```

```python
from argus_cortex.moderation import NudeNetClient, SingGuardClient, rule_matches

nudenet = NudeNetClient("http://nudenet:8080")                  # its origin; /infer is appended
result = nudenet.check(image_bytes, "beach.jpg")
result.exposed_score    # 0.0-1.0 over DEFAULT_EXPOSED_LABELS; result.labels = per-class maxima

guard = SingGuardClient("http://guard:9150", policy=None)  # None = SingGuard's default rules
# thinking="fast" (default) is a verdict and rule; "fast-slow" also writes why; "slow" writes why
# with no fast verdict ahead of the reasoning; "cascade" is fast, then slow only for what fast
# flagged (the last two: agent-composer's guard or argus-cull's singguard service).
verdict = guard.check(image_bytes, text="the prompt, if any")
preflight = guard.check_text("the prompt")    # no image: judge a prompt before it is run
verdict.safe, verdict.rules   # False, ["B. Real-World Crimes & Public Safety"]
any(rule_matches(r, "B") for r in verdict.rules)   # match a rule by letter or full name
```

```python
from argus_cortex.moderation import OcrClient

reader = OcrClient("http://ocr:8133")       # argus-retina-ocr's origin; /infer is appended
text = reader.read(image_bytes, "diploma.jpg")
text.transcript()                           # "KONGLIGA SVENSKA\nafProfessor\nenriBequerel\n…", in reading order
text.contains("af Professor")               # True: compared without case, spaces or punctuation
text.contains("Henrik Bohr")                # False: the caption claims text the image doesn't carry
text.contains("Henri Becquerel", min_score=0.9)   # only count lines read with at least this confidence
```

```python
from argus_cortex.moderation import SingGuardClient, policies

guard = SingGuardClient("http://guard:9150", policy=policies.policy_text("adult-granular"))
verdict = guard.check(image_bytes)
illegal = [r for r in verdict.rules if policies.is_illegal("adult-granular", r)]   # A, H or I
policies.mode("adult-granular"), policies.mode("default")   # "nsfw", "sfw"
```

Stages ask for a policy by name; `policies` holds each one's text, the rules that mean illegal content under it, and its SFW/NSFW mode (`default` and `sfw-*` are SFW). The known names are `policies.POLICIES`; any other name raises `ModerationConfigError` (an `sfw-*` name gets mode `sfw` but has no text):

| Policy | Mode | Illegal rules |
|---|---|---|
| `default` (SingGuard's own rules, no text sent) | sfw | none |
| `adult` | nsfw | A |
| `adult-granular` | nsfw | A, H, I |
| `adult-cautious` | nsfw | A |
| `adult-cinematic` | nsfw | A |

`adult-granular`, `adult-cautious` and `adult-cinematic` are under evaluation against `adult`; one adult policy remains at release, beside `default`.

```python
from argus_cortex.gpu import GpuLeaseTimeout, coordinator_from_env

gpu = coordinator_from_env()   # ARGUS_GPU_COORDINATOR=lease, ARGUS_GPU_LEASE_PATH=/run/argus-gpu/argus-gpu.lock
try:
    with gpu.lease(caller="faces", min_vram_mb=1500):   # one argus job at a time, and 1.5 GB free
        run_the_model()
except GpuLeaseTimeout:
    ...   # no slot in time: back off, or answer 503
```

Through the broker, the same code can ask for a placement and honour a yield:

```python
gpu = coordinator_from_env()   # ARGUS_GPU_BROKER_URL=http://<GPU_HOST>:8120 (+ ARGUS_GPU_BROKER_TOKEN)
async with gpu.alease(caller="expand", min_vram_mb=6000, target="ollama:qwen3:8b", priority="interactive") as lease:
    ollama = lease.base_url or settings.ollama_url   # the node the broker placed it on, else your own
    ...
with gpu.lease(caller="bake", min_vram_mb=9000, target="comfyui", priority="batch", preemptible=True) as lease:
    for tile in tiles:
        if lease.should_yield():
            break   # requeue the rest; a higher-priority job wants the card
        bake(tile)
```

Each `check()` raises `CheckFailed` (`NudeNetCheckFailed` / `GuardCheckFailed`) for a network error or an unusable answer, so a caller checking many images can record "unchecked" against the one image — and should treat unchecked as *not* safe. Bad configuration raises `ModerationConfigError`, whose message never echoes the URL.

```python
from argus_cortex.store import open_lineage_store, SourceAsset, Caption, HumanEdit

# no-op if CORTEX_PG_URL is unset; PostgresLineageStore if it's set
store = open_lineage_store()          # reads CORTEX_* from the environment
store.ensure_schema()                 # idempotent bootstrap of the lineage tables

# one atomic unit — the asset + caption + edit commit together or not at all
with store.transaction():
    asset_id = store.record_asset(SourceAsset(uri="immich://…", sha256="…"))
    # lens emits a CaptionResult; cortex ingests it (cortex never imports lens;
    # .importlinter contract no-sibling-argus-packages)
    cap_id = store.record_caption(asset_id, Caption.from_caption_result(result, profile={...}))
    store.record_edit(cap_id, HumanEdit(edited_caption="…", editor="alice"))

# the (model_caption, edited_caption) pairs the summariser feedback loop trains on
pairs = store.caption_edit_pairs()
```

```python
from argus_cortex.embeddings import check_vector
from argus_cortex.store import open_vector_store, EMBEDDING_SPACE_FIELD, IMAGE_COLLECTION

# no-op if CORTEX_QDRANT_URL is unset; QdrantVectorStore if it's set
vec = open_vector_store()
vec.ensure_collection(IMAGE_COLLECTION, dim=768)   # idempotent

# store an embedding you computed, tagged with its lineage id
check_vector("openai-clip-vit-l-14", embedding)   # argus_cortex.embeddings: right length, unit norm
vec.upsert(IMAGE_COLLECTION, point_id=cap_id, vector=embedding,
           payload={"caption_id": cap_id, EMBEDDING_SPACE_FIELD: "openai-clip-vit-l-14"})

# retrieve similar past captions to steer the summariser (few-shot)
hits = vec.search(IMAGE_COLLECTION, vector=query_embedding, top_k=5)
similar_caption_ids = [h.payload["caption_id"] for h in hits]   # join back to Postgres
```

```python
from argus_cortex.store import open_blob_store

# no-op if CORTEX_S3_ENDPOINT / CORTEX_S3_BUCKET are unset; S3BlobStore if set
blobs = open_blob_store()
blobs.ensure_bucket()

# content-addressed: the returned key IS the sha256 (== source_asset.sha256)
sha = blobs.put_content_addressed(image_bytes, content_type="image/jpeg")
data = blobs.get(sha)                    # bytes, or None if absent
link = blobs.url(sha, expires=3600)      # presigned GET URL
```

## Install

```bash
uv pip install argus-cortex              # core (pydantic only)
uv pip install "argus-cortex[remote]"    # + httpx for RemoteBackend and the GPU broker client
uv pip install "argus-cortex[server]"    # + starlette for argus_cortex.server (WriteGuard, env_flag)
uv pip install "argus-cortex[postgres]"  # + psycopg for the lineage store
uv pip install "argus-cortex[qdrant]"    # + qdrant-client for the vector store
uv pip install "argus-cortex[s3]"        # + minio for the blob store
uv pip install "argus-cortex[images]"    # + Pillow for SingGuardClient downscaling (on by default)
uv pip install "argus-cortex[audio]"     # + soundfile and numpy for limits.open_audio (WAV/FLAC)
uv pip install "argus-cortex[gpu]"       # + nvidia-ml-py for the GPU lease's free-VRAM probe
uv pip install "argus-cortex[yaml]"      # + PyYAML for reading a gpu-tenant.yaml (JSON needs nothing)
```

The stateful services are configured via `CORTEX_*` env vars — see [`.env.example`](.env.example). Each is optional: leave a URL unset and that feature degrades to a no-op.

## Develop

```bash
make install   # venv + editable install with the "dev" extras
make test
make lint
```

## CI / Release

- **CI** runs via the shared [`argus-ci`](https://github.com/smk762/argus-ci) reusable workflow.
- **Release** publishes to PyPI (OIDC trusted publishing) on `v*` tags. No container image — this is a library.
- Versioning is derived from git tags via `hatch-vcs` — tag `vX.Y.Z` to cut a release.

This repo was scaffolded from [`argus-pkg-template`](https://github.com/smk762/argus-pkg-template).
Run `copier update` to pull template changes (CI, release, tooling).
