# The Argus suite: map for agents

Every Argus repo and what it owns. **Before building a feature, check "Need it? Use it";** if a sibling does it, call
that sibling (HTTP, or its library) instead of rebuilding it. Details live in each repo's README and `docs/`.

**Keep it current.** A PR that adds, removes or renames a repo, changes its Kind or Port, or changes what it owns in
"Need it? Use it" updates this file in argus-cortex in the same release.

## Repos

GitHub: `smk762/<repo>`. Ports are each service's default; studio, cull and lightbox each publish 3000 from their own
compose stack, so run one at a time or remap the host port.

| Repo | Kind | Port | What it is for |
|---|---|---|---|
| **argus-cortex** | library | n/a | Shared foundation every Python service imports: contracts, schemas, guards, GPU leasing, moderation clients, settings, paved-road helpers and brand. |
| **argus-quarry** | service | 8102 | Acquire public-domain and CC0 images with licence and provenance into a category-sorted raw pool. |
| **argus-curator** | service | 8101 | Decide which images or speech clips belong in a training set, and export them ranked and split. |
| **argus-lens** | service | 8100 (8080 standalone) | Structured, category-bucketed captions (tags + prose, LLM-refined, prose claims checked against tags, OCR and pose), `.txt` sidecars and XMP keywords for images. |
| **argus-forge** | service | 8103 | Turn a curated, captioned export into runnable LoRA training configs, and run training on a trusted host. |
| **argus-proof** | service | 8104 | Evaluate a trained LoRA or voice fine-tune against its dataset with sample grids, scores and a pass/fail verdict. |
| **argus-atlas** | service | 8105 | Bake georeferenced fantasy-map overlays from real terrain into GeoTIFF and PMTiles. |
| **argus-realms** | UI (static) + server | 8110 | Demo sites for atlas: styled real-world maps (big areas served from R2 by its tile Worker), and a tick-based territory game on them. |
| **argus-darkroom** | service | 8106 | Guarded image generation: checks prompt and output, generates via ComfyUI (optionally in a body pose, through puppet), and records every attempt. |
| **argus-survey** | service | 8107 | Survey-grade point-cloud deliverables for land surveyors, with explicit datum operations and a recorded job. |
| **argus-mint** | service | 8108 | Provenance tokens for game assets: reviewed templates rendered, approved by people, pinned and minted on-chain. Teasers can be posed with puppet keypoints. |
| **argus-mask** | service | 8109 | A talking face in the browser, driven by audio or text, with consent-checked faces and voices from any echo engine. |
| **argus-puppet** | service | 8220 | Body pose for LoRA sets: keypoints, pose diversity, pose copying, and ControlNet pose images. |
| **argus-iris** | service | 8120 (agent 9110) | GPU lease broker for a fleet of nodes: decides whether, where and when a GPU job may run. |
| **argus-retina** | service (images) | 8130–8137 | Shared stateless detector servers (nudity, watermark, OCR, synthetic, C2PA, guard, faces); AGPL, reached only over HTTP. |
| **argus-echo** | service (images) | 8140–8142 and 8145 TTS, 8144 STT (Wyoming 10240–10244) | The suite's speech services: text to speech, voice cloning and speech to text, one image per engine. |
| **argus-scout** | service | 8400 | Advisory homelab intelligence: briefings and recommendations from telemetry and status events; it never acts. |
| **argus-squire** | service | unassigned | The suite's acting agent (scaffold): every action goes through a separate broker holding policy, caps, credentials and the audit log. |
| **argus-herald** | CLI + UI | 8787 | Release broadcaster: drafts announcements per platform and publishes only what a person approves. |
| **argus-studio** | UI + compose | 3000 | The suite web UI, and the compose stack that runs the services from images. |
| **argus-safelight** | UI | 3097 | Demo UI for darkroom. |
| **argus-cull** | UI + compose | 3000 | Demo UI for curator: which images make the set and why. |
| **argus-lightbox** | UI (static) + compose | 3000 | Demo gallery navigated by lens captions. |
| **argus-sightline** | UI | 3107 | Workspace UI for survey. |
| **argus-assay** | UI | 3108 | Review UI for mint: moderators and owners approve cards, templates and teasers. |
| **argus-handbook** | docs (static) | n/a | The suite's public docs site: external service setup, and every package's docs behind an opsec gate. |
| **argus-halo** | infra | n/a | Terraform for a public, read-only demo deployment of the suite; not currently running. |
| **argus-ci** | infra | n/a | Reusable GitHub Actions workflows and actions (CI with type/coverage gates, suite checks, docs checks, lint rules, demo deploys), released as SHA-pinnable `v1.x.y` tags, signed with git-bolt from `v1.3.0` so a consumer can verify its pin. |
| **argus-pkg-template** | infra | n/a | Copier template for new Argus Python packages, including their release workflow. |

**How they fit.** LoRA pipeline: `quarry → curator → lens → forge → (trainer) → proof → atlas`, sharing cortex's
`TargetProfile`. Darkroom is how the suite generates images. Retina serves the detectors other stages call. UIs are thin
clients: the service decides. Pairs: darkroom ↔ safelight · curator ↔ cull · lens ↔ lightbox · survey ↔ sightline ·
mint ↔ assay · atlas ↔ realms; studio has pages for most services.

## Need it? Use it

| Need | Use | Don't |
|---|---|---|
| Generate, rework or inpaint an image, optionally posed | **darkroom** `POST /generate/stream` | Call ComfyUI directly, or drive your own backend for new work. |
| Check an image for nudity, or text/an image against a policy | `argus_cortex.moderation` `NudeNetClient`, `SingGuardClient`, pointed at **retina** | suite rule agpl-import; no own nudity or policy definitions. |
| Read the text in an image | **retina** OCR via `argus_cortex.moderation` `OcrClient` | Ask a VLM to transcribe it. |
| Detect watermarks, or a second nudity opinion (EraX) | **retina** `argus-retina-watermark`, `argus-retina-erax` `POST /infer` | suite rule agpl-import |
| Score whether an image looks generated | **retina** `argus-retina-synthetic` `POST /synthetic` | Treat the score as a verdict. |
| Read a C2PA Content Credentials manifest | **retina** `argus-retina-c2pa` `POST /c2pa` | Treat a missing manifest as proof it's real. |
| Face boxes, embeddings, pose and age | **retina** `argus-retina-faces` `POST /faces` | Import InsightFace into your stage. |
| Jump retina's batch queue | `X-Argus-Priority` (`argus_cortex.gpu_wire.PRIORITY_CLASSES`, not `interactive`) on **retina** `POST /infer` | Run your own detector, or send `realtime` for bulk work. |
| Share the GPU with other services | `argus_cortex.gpu` `coordinator_from_env`, `Footprint`, `lease_failure`, plus a committed `gpu-tenant.yaml`; Ollama calls lease `ollama:<model>` and use the grant's `base_url` | Keep your own idle-unload policy or lease helpers, or call a GPU-backed Ollama unleased. |
| Let iris unload and reload your model | The resident contract: `argus_cortex.admin_evict` / `admin_wake`, `ModelState` for `model_state` | Invent lifecycle routes or an idle timer iris can't see. |
| Report health and version, or be found by the suite | `argus_cortex.service.install_health` | suite rules handrolled-health, service-peer-label |
| A setting several services share | The suite file, `argus_cortex.settings.get` (`get_int` for a number) | Copy the value into each repo's `.env`. |
| A service's own variable, or its `.env.example` | `argus_cortex.settings.Setting` | Rename a variable without an alias, or hand-edit `.env.example`. |
| The URL of another service | `argus_cortex.peers.peer_url` | suite rule peer-url-fallback |
| Bind a service, or gate its write routes with a token | `argus_cortex.server` `DEFAULT_BIND`, `api_token`; callers send `argus_cortex.peers.peer_auth_headers` | Bind `0.0.0.0` by default, or hand-roll a token check. |
| Call a local or hosted model | `argus_cortex.backends` `RemoteBackend` | suite rule model-call-bypass |
| Name the model behind a stored embedding | `argus_cortex.embeddings` `comparable` | Compare vectors from two spaces because lengths match. |
| Version a wire payload, commit its schema | `argus_cortex.wire` `make_versioned_base`, or `version_check` in a class body for mypy | Ship an unversioned contract. |
| Guard a FastAPI server's writes, or run read-only | `argus_cortex.server` `WriteGuard` | Use `BaseHTTPMiddleware` (it buffers streams). |
| Join a request path onto a directory, or name a file from an id or upload | `argus_cortex.fs` `safe_join`, `safe_name` (`is_safe_name` to test) | suite rule request-path-to-fs |
| Write a file a crash can't leave half-written | `argus_cortex.fs.write_atomic` | Write in place. |
| Fetch a URL from a request, manifest or another service | `argus_cortex.net` `fetch` | suite rule request-url-outbound |
| Protect an admin route with a token | `argus_cortex.auth` `bearer`; a dev opt-out only via `admin_bearer` | suite rules token-compare, admin-fail-open |
| Read a request body, upload, base64 or image from a client | `argus_cortex.limits` `read_body` | Read client bytes without a size cap. |
| Read an audio clip from a client or a folder | `argus_cortex.limits.open_audio` | Trust a header's length. |
| Link a package (a post, a card, a README) | `argus_cortex.suite_links.link_for` | Hard-code a link. |
| Read or write XMP sidecars | `argus_cortex.xmp` | Overwrite another stage's properties. |
| Stamp a record with the current time | `argus_cortex.utc_now_iso` (`utc_now` for a `datetime`) | Write another helper, or a naive local time. |
| Clamp a score to [0, 1] | `argus_cortex.clamp01` (NaN gives 0) | Write another `_clamp01`. |
| Hash bytes or a file to record or compare | `argus_cortex.sha256_hex`, `sha256_file` (`sha256_cached` for big files) | Write another helper. |
| Record lineage, embeddings or blobs | `argus_cortex.store` `open_lineage_store` | Add a database to a single stage. |
| Record where a face, voice or image came from | `argus_cortex.provenance` `Provenance` | Define your own provenance kinds. |
| Check a real person's consent for their face or voice | `argus_cortex.consent` `consent_valid`; records written by **mask** | Put the subject's name, or its hash, in an export. |
| The training target (modality, style, category) | `argus_cortex.taxonomy` `TargetProfile` | Copy the literals. |
| Acquire or search public-domain photos with provenance | **quarry** `GET /archives/{name}/search`, `quarry export` | Scrape inside another stage. |
| Score, dedupe, rank or split images or speech clips | **curator** `POST /export` | Re-rank or re-split a curated set yourself. |
| Body pose, pose diversity, or a pose ControlNet image | **puppet** `POST /pose`; read its replies with `argus_cortex.pose_wire` | Load a pose model, or parse pose JSON by hand. |
| Shortlist source portraits for a mask face | **curator** `face_source` | Pick a face source by eye. |
| Caption or keyword images, or an Immich library | **lens** `POST /caption`, `/immich/caption/stream` | Prompt your own VLM for training captions, or overwrite a person's Immich description. |
| Training configs, or evaluating a LoRA | **forge**, **proof** | |
| Reuse the setup a LoRA passed evaluation with | **proof** `GET /report/{run_id}/manifest` | Re-enter the setup by hand. |
| Terrain, georeferencing, map tiles | **atlas** (stylised), **survey** (survey-grade) | |
| Point clouds, DTM/DSM, volumes, datum transformations | **survey** `POST /jobs/{id}/{step}` | Let PROJ pick a transformation. |
| Speech from text, a cloned voice, or text from speech | **echo** `POST /synthesise/stream`, XTTS `/clone-voice`, whisper `POST /transcribe` | Clone a voice without consent, or bundle an ASR model. |
| A face that speaks, or a splat head from a portrait | **mask** `POST /speak`, guided builder `/guided.html` | Animate a face yourself, or call LAM from another service. |
| On-chain provenance, IPFS, game-asset cards, reviewed teasers | **mint** `argus-mint serve` | Send free text to a model. |
| Homelab briefings, spoken status updates, which services are down | **scout** (send it a status event) | Act on a recommendation without a person. |
| Run the whole stack locally | **studio** `compose.yaml` | |
| Announce a release, or post about the suite | **herald** `argus-herald poll` | Post without review. |
| A new Python package, or CI | **argus-pkg-template**, **argus-ci** | Copy another repo's tooling by hand. |
| Host a demo or static site | **argus-ci** `actions/pages-deploy@v1` | Deploy production from every `dev` commit. |
| Check that pinned actions (argus-ci, third-party) are what was pinned | **argus-ci** README "Versioning": git-bolt `verify pins` (ADR-0013) | Trust a SHA-1 pin alone, or read the signing key from the commit being checked. |
| A logo, favicon, README header or social preview | **cortex** `brand/` | Draw or recolour a mark. |

## Shared rules

Suite-level checks are argus-ci's `suite-rules.yml` rules (a `v1.x.y` release, pinned by SHA). A rule that can't be a lint says which tests hold it
(argus-ci#19).

| Rule | Enforced by |
|---|---|
| Shared code lives in cortex: import it, don't copy it. | suite rule `cortex-copy`: no local `safe_join`, `safe_name`, `env_flag`, `WriteGuard` or `DEFAULT_EXPOSED_LABELS`; `cortex-fs-copy`: no hand-written containment helper |
| Provenance first: what the suite serves or trains on carries source and licence; unlicensed input is refused. | Per repo (quarry, curator, mask); not a lint (argus-ci#19) |
| Optional heavy dependencies are lazy imports behind extras. | Cortex only (`test_rules::test_top_level_import_loads_no_optional_extra`); **UNENFORCED** suite-wide; per-repo base-deps import test (argus-ci#19) |
| A missing service config fails open to a no-op, never a crash. | Cortex only (the `open_*_store` tests); **UNENFORCED** suite-wide; per-repo tests (argus-ci#19) |
| A path built from a request or from data joins its root through `argus_cortex.fs` (`safe_join`, `is_within`). | suite rules `request-path-to-fs`, `data-path-join` |
| Talk across repos over HTTP or a versioned wire schema, never by reading another repo's files. | suite rule `sibling-checkout-read` |
| Never import NudeNet (AGPL-3.0); call a server over HTTP. | suite rule `agpl-import` (nudenet, ultralytics, `importlib` too); cortex also bans it with ruff `TID251` |

## ADRs

Decisions are MADR files in the repo's `docs/adr/` (suite-wide ones in cortex's `docs/adr/`, format ADR-0001). **Check
`docs/adr/` before changing something that looks deliberate.** argus-ci's suite-check (`adr/decisions.py`) fails a PR
that needs an ADR, a citation or a `no-adr:` reason; its docstring lists the triggers and its error names those hit. Agents may draft ADRs; they
stay `proposed` until a person accepts. An accepted ADR is never edited: supersede it with a new one.

## Local checkouts

The maintainer's siblings live under `~/`, so the paths are `../argus-<name>`, with two exceptions:
- cortex is `../argus-core`, the path the import block below reads. A clone named after the repo, `argus-cortex`,
  needs a link beside it (`ln -s argus-cortex ../argus-core`); without one, the import falls back to the URL;
- studio is `../argus-vision-demo`.

Directories named `argus-<repo>-<topic>` are worktrees of `<repo>`, not separate repos.

These paths are for reading a sibling's docs (README, `docs/`, CLAUDE.md) and for working in it. They are never a
dependency: no code, test, build or CI step reads another repo's checkout (suite rule `sibling-checkout-read`).

## The import block (every repo's CLAUDE.md)

```markdown
## Argus suite
<!-- argus-suite: keep this block; argus-ci checks for it -->
This repo is part of the Argus suite. The suite map below lists every sibling and what it owns; check it before
building something a sibling may already do. **On every release, update this repo's row and capabilities in
argus-cortex's SUITE.md** (a PR to argus-cortex in the same release).

@../argus-core/SUITE.md

Not checked out? Read https://github.com/smk762/argus-cortex/blob/dev/SUITE.md
```
