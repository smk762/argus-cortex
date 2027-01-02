# The Argus suite: map for agents

Every Argus repo and what it owns. **Before building a feature, check "Need it? Use it";** if a sibling does it, call
that sibling (HTTP, or its library): an empty "Don't" means don't hand-roll it. Details live in each repo's README and
`docs/`.

**Keep it current.** A PR that adds, removes or renames a repo, changes its Kind or Port, or changes what it owns in
"Need it? Use it" updates this file in argus-cortex in the same release.

## Repos

GitHub: `smk762/<repo>`. Ports are each service's default. The compose stacks of studio, cull, lightbox and darkroom (for
safelight) all publish 3000: run one at a time or remap the host port.

| Repo | Kind | Port | What it is for |
|---|---|---|---|
| **argus-cortex** | library | n/a | Shared foundation every Python service imports: contracts, guards, GPU leasing, moderation clients, settings, helpers and brand. |
| **argus-quarry** | service | 8102 | Acquire public-domain and CC0 images with licence and provenance into a category-sorted raw pool. |
| **argus-curator** | service | 8101 | Decide which images or speech clips (STT CER) belong in a training set, and export them ranked and split. |
| **argus-lens** | service | 8100 (8080 standalone) | Structured captions for images (tags and prose, checked against each other), written as `.txt` sidecars and XMP keywords. |
| **argus-forge** | service | 8103 | Turn a curated, captioned export into LoRA training configs, and run training on a trusted host. |
| **argus-proof** | service | 8104 | Evaluate a trained LoRA or voice fine-tune against its dataset with sample grids, scores and a pass/fail verdict. |
| **argus-atlas** | service | 8105 | Bake georeferenced fantasy-map overlays from real terrain into GeoTIFF and PMTiles. |
| **argus-realms** | UI (static) + server | 8110 | Demo sites for atlas: styled real-world maps, and a territory game on them. |
| **argus-darkroom** | service | 8106 | Guarded image generation via ComfyUI: checks prompt and output, and records every attempt. |
| **argus-survey** | service | 8107 | Survey-grade point-cloud deliverables for land surveyors, with recorded datum operations. |
| **argus-mint** | service | 8108 | Provenance tokens for game assets: reviewed templates rendered, approved by people, pinned to IPFS and minted on-chain. |
| **argus-mask** | service | 8109 (a2f 8112) | A talking face in the browser, driven by audio or text, with consent-checked faces and echo voices. |
| **argus-puppet** | service | 8220 | Body pose for LoRA sets: keypoints, pose diversity, pose copying, and ControlNet pose images. |
| **vramstoker** | service | 8120 (agent 9110) | GPU lease broker (was argus-iris): decides whether, where and when a GPU job may run. |
| **argus-retina** | service (images) | 8130–8137 | Shared stateless detector servers (nudity, watermark, OCR, synthetic, C2PA, guard, faces); AGPL, reached only over HTTP. |
| **argus-echo** | service (images) | 8140–8142 and 8145 TTS, 8144 STT (Wyoming 10240–10244) | The suite's speech services: text to speech, voice cloning and speech to text, one image per engine. |
| **argus-scout** | service | 8400 | Advisory homelab intelligence: briefings and recommendations from telemetry and status events; it never acts. |
| **argus-squire** | service | unassigned | The suite's acting agent, in planning: nothing acts yet. Every action will go through a separate broker holding policy and credentials. |
| **argus-tally** | service + CLI | 8410 | Normalise AI usage, quotas, plan windows and provider billing into one local store, served over HTTP. |
| **argus-herald** | CLI + UI | 8787 | Release broadcaster: drafts announcements per platform and publishes only what a person approves. |
| **argus-studio** | UI + compose | 3000 | The suite web UI, and the compose stack that runs the services from images. |
| **argus-safelight** | UI | 3097 | Demo UI for darkroom. |
| **argus-cull** | UI + compose | 3000 | Demo UI for curator: which images make the set and why. |
| **argus-lightbox** | UI (static) + compose | 3000 | Demo gallery navigated by lens captions. |
| **argus-sightline** | UI | 3107 | Workspace UI for survey. |
| **argus-assay** | UI | 3108 | Review UI for mint: moderators and owners approve cards, templates and teasers. |
| **argus-handbook** | docs (static) | n/a | The suite's public docs site: external service setup, and every package's docs. |
| **argus-halo** | infra | n/a | Terraform for a public, read-only deployment of the suite; not running. |
| **argus-ci** | infra | n/a | Reusable GitHub Actions workflows and actions (Python CI, suite and docs checks, lint rules, demo deploys), released as signed `v1.x.y` tags. |
| **argus-pkg-template** | infra | n/a | Copier template for new Argus Python packages, including their release workflow. |

**How they fit.** LoRA pipeline: `quarry → curator → lens → forge → (trainer) → proof`, sharing cortex's
`TargetProfile`. Darkroom is how the suite generates images. Retina serves the detectors other stages call. UIs are thin
clients: the service decides. Pairs: darkroom ↔ safelight · curator ↔ cull · lens ↔ lightbox · survey ↔ sightline ·
mint ↔ assay · atlas ↔ realms; studio has pages for most services.

**Beside the suite**, not in the table: **agent-composer** (RAG ingest and chat over local models), **ai-code-auditor**
(nightly code audit and work packs) and **argus-iris-homeassistant** (vramstoker's Home Assistant integration).

## Need it? Use it

| Need | Use | Don't |
|---|---|---|
| Generate, rework or inpaint an image, optionally posed | **darkroom** `POST /generate/stream` | Call ComfyUI directly. |
| Check an image for nudity, or text/an image against a policy | `argus_cortex.moderation` `NudeNetClient`, `SingGuardClient`, pointed at **retina** | Define nudity or policy yourself. |
| Estimate ages from faces and bodies (fail-closed) | **curator** `POST /faces?body=true` via `argus_cortex.moderation` `AgeClient` | Re-implement the `/faces` parser or HTTP call. |
| Call a detector server of your own | `argus_cortex.moderation.transport` | Your own HTTP client. |
| Read the text in an image | **retina** OCR via `argus_cortex.moderation` `OcrClient` | Ask a VLM to transcribe it. |
| Detect watermarks, get a second nudity opinion (EraX), score whether an image looks generated, or read its C2PA manifest | **retina** `argus-retina-watermark` or `-erax` `POST /infer`, `-synthetic` `POST /synthetic`, `-c2pa` `POST /c2pa` | Import the detector, or treat a score as a verdict or a missing manifest as proof it's real. |
| Face boxes, embeddings, pose and age | **retina** `argus-retina-faces` `POST /faces` | Import InsightFace. |
| Jump retina's batch queue | `X-Argus-Priority` (`argus_cortex.gpu_wire.PRIORITY_CLASSES`, not `interactive`) on **retina** `POST /infer` | Send `realtime` for bulk work. |
| Share the GPU with other services | `argus_cortex.gpu` `coordinator_from_env`, `Footprint`, `YieldingLease`, `lease_failure`, `parse_priority`, plus a committed `gpu-tenant.yaml`; Ollama calls lease `ollama:<model>` and use the grant's `base_url` | Keep your own idle-unload policy, or call a GPU-backed Ollama unleased. |
| Let vramstoker unload and reload your model | The resident contract: `argus_cortex.admin_evict` / `admin_wake`, `ModelState` for `model_state` | Invent lifecycle routes or an idle timer. |
| Report health and version, or be found by the suite | `argus_cortex.service.install_health` | |
| A setting several services share | The suite file, `argus_cortex.settings.get` (`get_int`, `env_flag`) | Copy the value into each repo's `.env`. |
| A service's own variable, or its `.env.example` | `argus_cortex.settings.Setting` | Rename a variable without an alias, or hand-edit `.env.example`. |
| The URL of another service | `argus_cortex.peers.peer_url` | |
| Bind a service, or gate its write routes with a token | `argus_cortex.server` `DEFAULT_BIND`, `api_token`; callers send `argus_cortex.peers.peer_auth_headers` | Bind `0.0.0.0` by default, or send a token by hand. |
| Call a local or hosted model | `argus_cortex.backends` `RemoteBackend` | |
| Name a stored embedding's model, or compare two | `argus_cortex.embeddings` `comparable`, `cosine_distance` | Compare vectors from two spaces. |
| Version a wire payload, commit its schema | `argus_cortex.wire` `make_versioned_base`, or `version_check` in a class body for mypy | Ship an unversioned contract. |
| Guard writes, Host, body, or read-only | `argus_cortex.server` `WriteGuard`, `HostGuard`, `BodyCap` | `BaseHTTPMiddleware`. |
| Join a request path to a directory, name a file from an id, unpack a tar | `argus_cortex.fs` `safe_join`, `safe_name`, `extract_tar` | |
| Download a file pinned by its sha256 | `argus_cortex.net.download` | Stream it to disk yourself. |
| Write a file a crash can't leave half-written | `argus_cortex.fs.write_atomic` | Write in place. |
| Fetch a URL from a request, manifest or another service | `argus_cortex.net` `fetch`; a configured peer: `open_peer` | Use your own client. |
| Tell if a host is self-hosted | `argus_cortex.net` `is_self_hosted_host` | |
| Protect an admin route with a token | `argus_cortex.auth` `bearer`; a dev opt-out only via `admin_bearer`; per-caller tokens: `consumer_bearer` | |
| Read body, upload, archive, file, base64, image, audio or `urllib` | `argus_cortex.limits` `read_body`, `read_member`, `read_file_capped`, `read_response`, `open_audio` | Uncapped read or trust header length. |
| Link a package (post, card, README) | `argus_cortex.suite_links.link_for` | |
| Read or write XMP sidecars | `argus_cortex.xmp` | Overwrite another stage's properties. |
| Stamp a record with the time, or read it back | `argus_cortex.utc_now_iso` (`utc_now` for a `datetime`), `parse_iso` (aware UTC, or `None`) | Naive local time. |
| Read a JSON Lines log, or one JSON file | `argus_cortex.read_jsonl`, `jsonl_rows`; `read_json_object` | `splitlines()`. |
| Run background jobs one at a time | `argus_cortex.worker.SerialWorker` | Write another job queue. |
| Clamp a score to [0, 1], or hash bytes or a file | `argus_cortex.clamp01` (NaN gives 0); `sha256_hex`, `sha256_file` (`sha256_cached` for big files) | Write another helper. |
| Record lineage, embeddings or blobs | `argus_cortex.store` `open_lineage_store` | Add a database to a single stage. |
| Record where a face, voice or image came from | `argus_cortex.provenance` `Provenance` | |
| Check a real person's consent for their face or voice | `argus_cortex.consent` `consent_valid`; records written by **mask** | Put the subject's name, or its hash, in an export. |
| The training target (modality, style, category) | `argus_cortex.taxonomy` `TargetProfile` | |
| Acquire or search public-domain photos with provenance | **quarry** `GET /archives/{name}/search`, `quarry export` | Scrape inside another stage. |
| Score, dedupe, rank or split images or speech clips | **curator** `POST /export` | Re-rank or re-split a curated set yourself. |
| Body pose, pose diversity, or a pose ControlNet image | **puppet** `POST /pose`; read its replies with `argus_cortex.pose_wire` | Load a pose model, or parse pose JSON by hand. |
| Shortlist source portraits for a mask face | **curator** `face_source` | Pick a face source by eye. |
| Caption or keyword images, or an Immich library | **lens** `POST /caption`, `/immich/caption/stream` | Prompt your own VLM, or overwrite a person's Immich description. |
| Training configs, evaluating a LoRA or voice, or the setup a LoRA passed with | **forge**; **proof**, `GET /report/{run_id}/manifest` | Re-enter the setup by hand. |
| Terrain, georeferencing, map tiles | **atlas** (stylised), **survey** (survey-grade) | |
| Point clouds, DTM/DSM, volumes, datum transformations | **survey** `POST /jobs/{id}/{step}` | Let PROJ pick a transformation. |
| Speech from text, a cloned voice, or text from speech | **echo** `POST /synthesise/stream`, XTTS `/clone-voice`, whisper `POST /transcribe` | Clone a voice without consent, or bundle an ASR model. |
| A face that speaks, or a splat head from a portrait | **mask** `POST /speak`, guided builder `/guided.html` | Call LAM from another service. |
| On-chain provenance, IPFS, game-asset cards, reviewed teasers | **mint** `argus-mint serve` | Send free text to a model. |
| Homelab briefings, spoken status updates, which services are down | **scout** (send it a status event) | Act on a recommendation without a person. |
| Provider billing, AI usage, quotas, credit balances or plan windows | **tally** `GET /v1/totals`, `/v1/windows`, `/v1/credits`, `/v1/google/usage` | Query a provider's billing or usage API inside another service. |
| Run the whole stack locally | **studio** `compose.yaml` | |
| Announce a release, or post about the suite | **herald** `argus-herald poll` | Post without review. |
| RAG over documents, or a chat gateway | **agent-composer** (its API) | Add Qdrant or chat logic to a stage. |
| A new Python package, or CI | **argus-pkg-template**, **argus-ci** | Copy another repo's tooling by hand. |
| Host a demo or static site | **argus-ci** `actions/pages-deploy`, pinned to a release's commit SHA (ADR-0018) | Deploy production from every `dev` commit. |
| Verify a pinned CI action | **argus-ci** git-bolt `verify pins` (ADR-0013) | Trust a SHA-1 pin alone. |
| Check published docs for private hosts, paths and names in a web UI's build | npm `@dragonhound/argus-cortex/opsec` (cortex `web/`) | Copy `opsec.mjs`. |
| Read a server-sent event stream or the light/dark scheme, or show the demos' family bar, in a web UI | npm `@dragonhound/argus-cortex/sse`, `/theme`, `/demo-strip` (cortex `web/`) | Copy another UI's file. |
| A logo, favicon, README header or social preview | **cortex** `brand/` | Draw or recolour a mark. |

## Shared rules

Lint rules are argus-ci's `suite-rules.yml`. **UNENFORCED** rules rely on review.

| Rule | Enforced by |
|---|---|
| Shared code lives in cortex: import it, don't copy it. | suite rules `cortex-*` |
| Provenance first: what the suite serves or trains on carries source and licence; unlicensed input is refused. | Per repo (quarry, curator, mask); **UNENFORCED** |
| Optional heavy dependencies are lazy imports behind extras. | `python-ci.yml` `base-import`, opt-in |
| A missing optional-service config fails open to a no-op, never a crash. Guards, consent checks, admin auth and GPU leases fail closed. | Cortex tests only; **UNENFORCED** suite-wide |
| A path built from a request or from data joins its root through `argus_cortex.fs` (`safe_join`, `is_within`). | suite rules `request-path-to-fs`, `*-path-join` |
| Talk across repos over HTTP or a versioned wire schema, never by reading another repo's files (opt-in dev build overrides excepted). | suite rule `sibling-checkout-read` |
| Never import NudeNet (AGPL-3.0); call a server over HTTP. | suite rule `agpl-import` |

## ADRs

Decisions are in each repo's `docs/adr/` (suite-wide ones in cortex's, format ADR-0001). **Check there before changing
something that looks deliberate.** Agents may draft ADRs; they stay `proposed` until a person accepts. Supersede an
accepted ADR, never edit it.

## Local checkouts

The maintainer's siblings live at `../argus-<name>`, with three exceptions:
- cortex is `../argus-core`, the path the import block reads. A clone named `argus-cortex` needs a link beside it
  (`ln -s argus-cortex ../argus-core`), or the import falls back to the URL;
- studio is `../argus-vision-demo`;
- vramstoker is `../argus-iris`, its old name.

`argus-<repo>-<topic>` directories are worktrees of `<repo>`. Read a sibling's docs there, or work in it. No code, test,
build or CI step but cortex's consumer check (ADR-0017) reads them. `@` imports exempt `sibling-checkout-read`.

## The import block (every repo's CLAUDE.md)

Copy it from [suite-import-block.md](https://github.com/smk762/argus-cortex/blob/dev/docs/suite-import-block.md).
