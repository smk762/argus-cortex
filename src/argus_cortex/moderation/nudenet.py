"""NudeNet client: nudity detection through a NudeNet server over HTTP.

The suite never imports NudeNet (AGPL-3.0): it posts images to a NudeNet
server and records the detections. Running that server is the deployer's
choice; cortex and the stages stay MIT.

Use a server running NudeNet's **640m** detector: argus-retina's
``ghcr.io/smk762/argus-retina-nudenet`` image (#79). The upstream ``ghcr.io/notai-tech/nudenet`` image bundles only
320n. The two models score the same image differently, so a threshold tuned on
one does not carry over to the other. :meth:`NudeNetClient.info` reports which
model a server runs; record it with the scores.

This module is also the suite's one definition of what counts as nudity:
:data:`DEFAULT_EXPOSED_LABELS`. Faces, covered body parts, and exposed feet,
belly, armpits or male chest are detected too but do not count towards
:attr:`NsfwResult.exposed_score`.

It is the suite's one content rating too: :func:`rate_content` reads an image's
detections as ``safe``, ``suggestive`` or ``explicit`` (:data:`ContentRating`).
A stage that needs a word for an image, not a score, uses that rubric and keeps
no cutoff of its own.

API: ``POST /infer`` with each image as a multipart field ``f1``, ``f2``, …,
answered by ``{"prediction": [[{"class", "score", "box"}, ...], ...],
"success": true}`` in field order. ``box`` is ``[x, y, w, h]`` in source
pixels, and the server drops detections scoring under
:data:`MIN_REPORTED_SCORE` (as does :func:`to_result`, whatever the server).

Note: the upstream ``ghcr.io/notai-tech/nudenet`` image reports ``y`` offset by
the letterbox padding on non-square images (scores are unaffected). It has no
``/health`` route either, so :meth:`NudeNetClient.info` returns an empty
:class:`NudeNetInfo` for it.
"""

from __future__ import annotations

from typing import Literal, cast, get_args

from pydantic import BaseModel, Field

from argus_cortex.moderation.transport import (
    CheckFailed,
    get_json,
    is_number,
    multipart_image,
    post_json,
    service_url,
    sibling_url,
)

# NudeNet's 18 detector classes, verbatim (they are its API vocabulary).
NudeNetLabel = Literal[
    "FEMALE_GENITALIA_COVERED",
    "FACE_FEMALE",
    "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_BREAST_EXPOSED",
    "ANUS_EXPOSED",
    "FEET_EXPOSED",
    "BELLY_COVERED",
    "FEET_COVERED",
    "ARMPITS_COVERED",
    "ARMPITS_EXPOSED",
    "FACE_MALE",
    "BELLY_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "ANUS_COVERED",
    "FEMALE_BREAST_COVERED",
    "BUTTOCKS_COVERED",
]
NUDENET_LABELS: tuple[NudeNetLabel, ...] = get_args(NudeNetLabel)
# The classes an image's exposed score (its "total" NSFW score) is taken over.
DEFAULT_EXPOSED_LABELS: tuple[NudeNetLabel, ...] = (
    "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "ANUS_EXPOSED",
)
# NudeNet servers report nothing scoring under this.
MIN_REPORTED_SCORE = 0.2

# A content rating read off NudeNet's detections (see rate_content). "explicit": an exposed class was reported (the
# five DEFAULT_EXPOSED_LABELS, from NudeNet's 0.2 floor). "suggestive": otherwise, a covered intimate class was
# (lingerie, swimwear). "safe": neither. Ordered from least to most.
ContentRating = Literal["safe", "suggestive", "explicit"]
CONTENT_RATINGS: tuple[ContentRating, ...] = get_args(ContentRating)
# The covered classes that make an image suggestive. A covered belly, feet or armpits do not.
SUGGESTIVE_LABELS: tuple[NudeNetLabel, ...] = (
    "FEMALE_BREAST_COVERED",
    "FEMALE_GENITALIA_COVERED",
    "BUTTOCKS_COVERED",
    "ANUS_COVERED",
)


class NsfwDetection(BaseModel):
    """One NudeNet detection."""

    label: NudeNetLabel
    score: float
    bbox: list[float] = Field(..., min_length=4, max_length=4, description="[x, y, w, h]")


class NsfwResult(BaseModel):
    """NudeNet's view of one image.

    Only detections scoring >= :data:`MIN_REPORTED_SCORE` are kept, so a class
    missing from ``labels`` scored below that. ``exposed_score`` is the highest score among
    :data:`DEFAULT_EXPOSED_LABELS`; filters can recompute it over another set.
    """

    detections: list[NsfwDetection] = Field(default_factory=list)
    # Highest score per class, highest first.
    labels: dict[NudeNetLabel, float] = Field(default_factory=dict)
    exposed_score: float = 0.0


class NudeNetInfo(BaseModel):
    """What a NudeNet server says it runs (its ``GET /health``). ``None``: the server did not say."""

    model: str | None = Field(None, description="The weights file, e.g. 640m.onnx.")
    resolution: int | None = Field(None, description="The inference resolution in pixels, e.g. 640.")

    @property
    def detector(self) -> str | None:
        """``'640m'`` or ``'320n'`` when :attr:`model` names one of NudeNet's detectors, else ``None``."""
        stem = (self.model or "").rsplit("/", 1)[-1].lower()
        return next((d for d in ("640m", "320n") if stem.startswith(d)), None)


class NudeNetCheckFailed(CheckFailed):
    """One image could not be checked by NudeNet."""


def exposed_score(labels: dict[str, float], exposed: tuple[str, ...] | list[str] = DEFAULT_EXPOSED_LABELS) -> float:
    """The highest score among the *exposed* classes (0.0 when none was detected)."""
    return max((labels[c] for c in exposed if c in labels), default=0.0)


def rate_content(nsfw: NsfwResult | None) -> ContentRating | None:
    """*nsfw*'s :data:`ContentRating`, or ``None`` when NudeNet did not check the image.

    ``explicit`` when a class in :data:`DEFAULT_EXPOSED_LABELS` reached :data:`MIN_REPORTED_SCORE`, else
    ``suggestive`` when a class in :data:`SUGGESTIVE_LABELS` did, else ``safe``. ``None`` is not ``safe``: an image
    nobody checked has no rating, and a caller that filters on ratings should leave it out.

    The cutoff is NudeNet's reporting floor, tuned on the 640m detector; 320n scores differently (see the module
    docstring). Moved from argus-curator, where it was written.
    """
    if nsfw is None:
        return None
    if exposed_score(cast("dict[str, float]", nsfw.labels)) >= MIN_REPORTED_SCORE:
        return "explicit"
    if any(nsfw.labels.get(label, 0.0) >= MIN_REPORTED_SCORE for label in SUGGESTIVE_LABELS):
        return "suggestive"
    return "safe"


def to_result(raw: list) -> NsfwResult:
    """One image's detections as recorded, plus the per-class maxima and exposed score."""
    known = set(NUDENET_LABELS)
    dets: list[NsfwDetection] = []
    for d in raw:
        if not isinstance(d, dict):
            continue
        label, score, box = d.get("class"), d.get("score"), d.get("box")
        if (
            not isinstance(label, str)
            or label not in known
            or not is_number(score)
            or score < MIN_REPORTED_SCORE
            or not isinstance(box, list)
            or len(box) != 4
            or not all(is_number(v) for v in box)
        ):
            continue  # an unknown class or malformed entry is not evidence either way
        dets.append(NsfwDetection(label=label, score=round(float(score), 4), bbox=[round(float(v), 1) for v in box]))
    dets.sort(key=lambda d: -d.score)
    labels: dict[str, float] = {}
    for d in dets:
        labels.setdefault(d.label, d.score)
    return NsfwResult(detections=dets, labels=labels, exposed_score=exposed_score(labels))


class NudeNetClient:
    """A NudeNet server at *base_url* (its origin, e.g. ``http://nudenet:8080``).

    Thread-safe: :meth:`check` holds no state, so one client can serve a pool.
    """

    def __init__(self, base_url: str, timeout: float = 30.0) -> None:
        self.url = service_url(base_url, "/infer", "NudeNet")
        self.health_url = sibling_url(self.url, "/infer", "/health")
        self.timeout = timeout

    def info(self) -> NudeNetInfo:
        """The server's model and resolution, from ``GET /health``.

        A server without the route (the upstream 320n image) or one that does not name its model gives an empty
        :class:`NudeNetInfo`. An unreachable server raises :class:`NudeNetCheckFailed`.
        """
        payload = get_json(self.health_url, self.timeout, "NudeNet", NudeNetCheckFailed, missing_ok=True)
        if not isinstance(payload, dict):
            return NudeNetInfo()
        model, resolution = payload.get("model"), payload.get("resolution")
        return NudeNetInfo(
            model=model if isinstance(model, str) and model else None,
            resolution=resolution if isinstance(resolution, int) and not isinstance(resolution, bool) else None,
        )

    def check(self, data: bytes, filename: str = "image") -> NsfwResult:
        """Post one image and parse the answer; raises :class:`NudeNetCheckFailed`."""
        body, content_type = multipart_image(data, filename)
        payload = post_json(self.url, body, content_type, self.timeout, "NudeNet", NudeNetCheckFailed)
        prediction = payload.get("prediction") if isinstance(payload, dict) else None
        if not (isinstance(payload, dict) and payload.get("success") is True and isinstance(prediction, list)):
            raise NudeNetCheckFailed("NudeNet did not report success")
        if len(prediction) != 1 or not isinstance(prediction[0], list):
            raise NudeNetCheckFailed(f"NudeNet returned {len(prediction)} results for one image")
        return to_result(prediction[0])
