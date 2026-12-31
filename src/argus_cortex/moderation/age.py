"""Age-estimate client: argus-curator's MiVOLO estimates from ``POST /faces?body=true`` over HTTP.

Services that guard real-person imagery (argus-puppet's pose library, argus-darkroom's output check) share one
fail-closed parser and HTTP client here:

* :func:`parse_age_payload` reads curator's ``POST /faces?body=true`` JSON into an :class:`AgeReading` (detected
  :class:`AgeFace` items plus every :class:`AgePerson` from the body pass). It raises :class:`AgeUnavailable` on
  anything that cannot vouch for the image: missing ``faces`` or ``people`` list, a source that is not one of *sources* (by default only ``mivolo``),
  a body pass that did not report ``people_check: ok``, a face without a finite non-negative estimate, an unmatched
  body without one, or a matched body whose ``face_index`` does not point at a returned face.
* :func:`min_age_from_payload` returns the lowest estimate in years across every face and body, or ``None`` when
  nobody was found.
* :class:`AgeClient` posts image bytes to ``<base_url>/faces?body=true`` through :func:`argus_cortex.net.fetch`
  with only the configured host allowed, curator's token when one is set
  (:func:`argus_cortex.peers.peer_auth_headers`: never over plain ``http://`` to a host nobody allowed), a per-read timeout and overall deadline, a reply byte cap, and no
  redirects. :meth:`AgeClient.status` probes ``GET /health?checks=0``.

An estimate is a tool's reading of an image, never a stated age. Configuration stays the caller's: pass the URL
from :func:`argus_cortex.peers.peer_url`, never one a request supplied.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from argus_cortex.moderation.transport import JSON_MAX_BYTES, CheckFailed, ModerationConfigError
from argus_cortex.peers import peer_auth_headers, peer_token

__all__ = [
    "ADULT_AGE",
    "DEADLINE_S",
    "DEFAULT_SOURCES",
    "MAX_REPLY_BYTES",
    "PROBE_TIMEOUT_S",
    "TIMEOUT_S",
    "AgeClient",
    "AgeFace",
    "AgePerson",
    "AgeReading",
    "AgeStatus",
    "AgeUnavailable",
    "min_age_from_payload",
    "parse_age_payload",
    "parse_age_years",
]

# Any face or body read under this keeps a frame out of adult-only pipelines.
ADULT_AGE = 18.0
# The estimators whose answer vouches for an image, as curator names them in ``source``.
DEFAULT_SOURCES: frozenset[str] = frozenset({"mivolo"})
# Per-read timeout and whole-call deadline of one check (curator queues for its GPU lease).
TIMEOUT_S = 30.0
DEADLINE_S = 60.0
PROBE_TIMEOUT_S = 2.0
MAX_REPLY_BYTES = JSON_MAX_BYTES
_TOKEN_UNSENDABLE = "the age check token is not printable ASCII"
_PEOPLE_CHECK_FAILED = frozenset({"detection_failed", "body_ages_failed"})


class AgeUnavailable(CheckFailed):
    """The age check cannot vouch for this image (callers fail closed)."""


class AgeFace(BaseModel):
    """One detected face's MiVOLO estimate: finite and non-negative, because ``NaN < 18`` is ``False``."""

    age_estimate_years: float = Field(ge=0, allow_inf_nan=False)
    bbox: tuple[float, float, float, float] | None = None


class AgePerson(BaseModel):
    """One person from curator's body pass, optionally linked to a face by ``face_index``."""

    bbox: tuple[float, float, float, float] | None = None
    age_estimate_years: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    face_index: int | None = None


class AgeReading(BaseModel):
    """Curator's validated ``POST /faces?body=true`` reading for one image."""

    faces: list[AgeFace] = Field(default_factory=list)
    people: list[AgePerson] = Field(default_factory=list)

    def min_age(self) -> float | None:
        """The lowest age estimate across every face and body, or ``None`` when nobody was found.

        A person without an estimate counts by the face they are matched to. One matched to no face in the reading
        has no known age, so this raises :class:`AgeUnavailable` rather than answer for the others, or ``None``.
        :func:`parse_age_payload` never returns such a reading, but one can be built directly.
        """
        ages = [f.age_estimate_years for f in self.faces]
        for person in self.people:
            if person.age_estimate_years is not None:
                ages.append(person.age_estimate_years)
            elif person.face_index is None or not 0 <= person.face_index < len(self.faces):
                raise AgeUnavailable("a person was found without an age estimate")
        return min(ages) if ages else None


class AgeStatus(BaseModel):
    """Whether a remote curator's ``POST /faces`` can run, from ``GET /health?checks=0``."""

    available: bool
    reason: str | None = None


def parse_age_years(value: object) -> float | None:
    """A finite, non-negative age estimate in years, or ``None``.

    ``bool`` is an ``int`` subclass and JSON can carry ``NaN``/``Infinity`` or an int past float range: none is an
    estimate (``NaN < 18`` is ``False``, so accepting one would let an age gate silently not fire).
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        years = float(value)
    except OverflowError:
        return None
    return years if math.isfinite(years) and years >= 0 else None


def _box(bbox: object) -> tuple[float, float, float, float] | None:
    if not isinstance(bbox, list | tuple) or len(bbox) != 4:
        return None
    coords: list[float] = []
    for item in bbox:
        if isinstance(item, bool) or not isinstance(item, int | float):
            return None
        try:
            coord = float(item)
        except OverflowError:
            return None
        if not math.isfinite(coord):
            return None
        coords.append(coord)
    return (coords[0], coords[1], coords[2], coords[3])


def _sendable(headers: dict[str, str]) -> bool:
    """Whether every value can go in a header. The HTTP client's error for one that cannot holds the value."""
    return all(value.isascii() and value.isprintable() and value == value.strip() for value in headers.values())


def _sources(sources: Iterable[str]) -> frozenset[str]:
    """*sources* as a set of names. An empty one, or a bare string (which would read as its letters), is a mistake."""
    if isinstance(sources, str):
        raise ModerationConfigError("sources must be a collection of names, not one string")
    names = tuple(sources)
    if not names or not all(isinstance(n, str) and n.strip() for n in names):
        raise ModerationConfigError("sources must name at least one age estimator")
    return frozenset(n.strip() for n in names)


def parse_age_payload(
    payload: object, *, require_bbox: bool = False, sources: Iterable[str] = DEFAULT_SOURCES
) -> AgeReading:
    """Validate curator's ``POST /faces?body=true`` JSON payload into an :class:`AgeReading`.

    *sources* lists the estimators to accept, for when curator's model changes; an answer naming any other, or none,
    cannot vouch. Set *require_bbox* to ``True`` when the caller needs bounding boxes for every face and unmatched person (for
    example, spatial overlap rules). Raises :class:`AgeUnavailable` on any malformed, partial or failed check.
    """
    accepted = _sources(sources)
    if not isinstance(payload, dict) or not isinstance(payload.get("faces"), list):
        raise AgeUnavailable("the age check returned no faces list")
    source = payload.get("source")
    if not isinstance(source, str) or source not in accepted:
        raise AgeUnavailable(f"the age check's source was {source!r}, not {' or '.join(sorted(accepted))}")
    check = payload.get("people_check")
    if isinstance(check, str) and check in _PEOPLE_CHECK_FAILED:
        raise AgeUnavailable(f"the body check failed ({check}): {payload.get('people_error') or ''}".rstrip(": "))
    if check != "ok":
        raise AgeUnavailable(f"the body check did not run (people_check {check!r})")
    raw_people = payload.get("people")
    if not isinstance(raw_people, list):
        raise AgeUnavailable("the age check returned no people list")

    faces: list[AgeFace] = []
    for item in payload["faces"]:
        if not isinstance(item, dict):
            raise AgeUnavailable("the age check returned a malformed face")
        years = parse_age_years(item.get("age_estimate_years"))
        if years is None:
            raise AgeUnavailable("the age check returned a face without an estimate")
        bbox = _box(item.get("bbox"))
        if require_bbox and bbox is None:
            raise AgeUnavailable("the age check returned a face without a valid bbox")
        faces.append(AgeFace(age_estimate_years=years, bbox=bbox))

    people: list[AgePerson] = []
    for item in raw_people:
        if not isinstance(item, dict):
            raise AgeUnavailable("the age check returned a malformed person")
        years = parse_age_years(item.get("age_estimate_years"))
        bbox = _box(item.get("bbox"))
        index = item.get("face_index")
        if index is not None:
            # bool is an int: True would pass for face 1. Out of range would vouch with a non-existent face.
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(faces):
                raise AgeUnavailable(f"the age check matched a person to face {index!r}, which it did not return")
            people.append(AgePerson(bbox=bbox, age_estimate_years=years, face_index=index))
            continue
        if years is None:
            raise AgeUnavailable("the age check returned a person without an estimate")
        if require_bbox and bbox is None:
            raise AgeUnavailable("the age check returned a person without a valid bbox")
        people.append(AgePerson(bbox=bbox, age_estimate_years=years, face_index=None))

    return AgeReading(faces=faces, people=people)


def min_age_from_payload(payload: object, *, sources: Iterable[str] = DEFAULT_SOURCES) -> float | None:
    """The lowest age estimate in curator's ``POST /faces?body=true`` answer; ``None`` when it found nobody."""
    return parse_age_payload(payload, require_bbox=False, sources=sources).min_age()


class AgeClient:
    """Age estimates from argus-curator's ``POST /faces?body=true`` at *base_url* (from settings only).

    Only an answer naming one of *sources* vouches. The call carries curator's token, read from each variable in
    *token_env* and then ``ARGUS_CURATOR_API_TOKEN``.

    Needs ``argus-cortex[remote]`` (``httpx``) when HTTP calls run.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = TIMEOUT_S,
        deadline: float = DEADLINE_S,
        max_reply_bytes: int = MAX_REPLY_BYTES,
        sources: Iterable[str] = DEFAULT_SOURCES,
        token_env: tuple[str, ...] = (),
    ) -> None:
        try:
            parts = urlsplit(base_url.strip())
            port = parts.port
        except ValueError:  # its message can quote part of a password, so it is neither repeated nor chained
            raise ModerationConfigError("the age check URL is malformed") from None
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ModerationConfigError("the age check URL must be an http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ModerationConfigError("the age check URL must not include credentials")
        if isinstance(token_env, str):
            raise ModerationConfigError("token_env must be a collection of variable names, not one string")
        base = base_url.strip().rstrip("/")
        self.base_url = base
        self.sources = _sources(sources)
        self.token_env = tuple(token_env)
        self.url = base + "/faces?body=true"
        self.health_url = base + "/health?checks=0"
        port = port or (443 if parts.scheme == "https" else 80)
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        self._allow = (f"{host}:{port}",)
        self.timeout = timeout
        self.deadline = deadline
        self.max_reply_bytes = max_reply_bytes

    def read(self, data: bytes, *, require_bbox: bool = False) -> AgeReading:
        """POST *data* to curator's ``/faces?body=true`` and return the validated :class:`AgeReading`."""
        auth = peer_auth_headers("curator", self.url, *self.token_env)
        if not _sendable(auth):  # refused here: raised by the HTTP client, the token would be in the traceback
            raise AgeUnavailable(_TOKEN_UNSENDABLE)
        try:
            from argus_cortex.net import FetchFailed, UrlRefused, fetch

            reply = fetch(
                self.url,
                method="POST",
                content=data,
                headers={"Content-Type": "application/octet-stream", **auth},
                allow_hosts=self._allow,
                timeout=self.timeout,
                deadline=self.deadline,
                max_bytes=self.max_reply_bytes,
                max_redirects=0,
            ).raise_for_status()
        except ImportError as exc:  # pragma: no cover - httpx comes with argus-cortex[remote]
            raise AgeUnavailable(f"the age check needs httpx (argus-cortex[remote]): {exc}") from exc
        except FetchFailed as exc:
            raise AgeUnavailable(f"the age check answered HTTP {exc.status}") from exc
        except (UrlRefused, OSError, UnicodeError) as exc:  # UnicodeError: a URL that cannot be encoded
            raise AgeUnavailable(f"the age check could not be reached: {exc}") from exc
        if 300 <= reply.status < 400:
            raise AgeUnavailable(f"the age check answered a redirect (HTTP {reply.status}); it is not followed")
        try:
            payload = json.loads(reply.body)
        except ValueError as exc:
            raise AgeUnavailable("the age check's answer is not JSON") from exc
        return parse_age_payload(payload, require_bbox=require_bbox, sources=self.sources)

    def min_age(self, data: bytes) -> float | None:
        """The lowest estimate over every face and body in *data*, or ``None`` when nobody was found."""
        return self.read(data, require_bbox=False).min_age()

    def status(self, *, timeout: float = PROBE_TIMEOUT_S) -> AgeStatus:
        """Probe ``GET /health?checks=0`` to see whether curator reports ``faces`` or one of :attr:`sources`.

        Because ``/health`` does not report which estimator curator runs, this can report available while :meth:`read`
        refuses a mismatched ``source``.
        """
        try:
            from argus_cortex.net import UrlRefused, fetch

            reply = fetch(
                self.health_url,
                method="GET",
                allow_hosts=self._allow,
                timeout=timeout,
                deadline=timeout * 2,
                max_bytes=self.max_reply_bytes,
                max_redirects=0,
            )
        except ImportError as exc:  # pragma: no cover - httpx comes with argus-cortex[remote]
            return AgeStatus(available=False, reason=f"the age check needs httpx (argus-cortex[remote]): {exc}")
        except (UrlRefused, OSError, UnicodeError):
            return AgeStatus(available=False, reason="age check did not answer")
        if reply.status >= 500:
            return AgeStatus(available=False, reason=f"age check /health returned HTTP {reply.status}")
        try:
            body = json.loads(reply.body) if reply.body else {}
        except ValueError:
            return AgeStatus(available=False, reason="age check /health was not curator faces")
        if not isinstance(body, dict):
            return AgeStatus(available=False, reason="age check /health was not curator faces")
        if body.get("faces") is True or any(body.get(s) is True for s in self.sources):
            has_token = bool(peer_token("curator", *self.token_env))
            headers = peer_auth_headers("curator", self.url, *self.token_env)
            would_send = bool(headers)
            if not _sendable(headers):  # read() refuses it whatever curator needs
                return AgeStatus(available=False, reason=_TOKEN_UNSENDABLE)
            needs_token = body.get("api_token_required")
            if needs_token is not False and has_token and not would_send:
                return AgeStatus(
                    available=False,
                    reason="curator token is configured but will not be sent over plain http",
                )
            if needs_token is True and not would_send:
                return AgeStatus(
                    available=False,
                    reason="curator requires a token and none would be sent",
                )
            return AgeStatus(available=True)
        if "faces" in body or any(s in body for s in self.sources):
            return AgeStatus(available=False, reason="curator reports faces unavailable")
        return AgeStatus(available=False, reason="age check /health was not curator faces")
