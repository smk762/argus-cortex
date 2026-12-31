"""Tests for argus_cortex.moderation.age: fail-closed /faces?body=true parsing and AgeClient."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from argus_cortex import net
from argus_cortex.moderation import (
    ADULT_AGE,
    AgeClient,
    AgeFace,
    AgePerson,
    AgeReading,
    AgeUnavailable,
    ModerationConfigError,
    min_age_from_payload,
    parse_age_payload,
    parse_age_years,
)


def answer(faces=(), people=(), check="ok", **extra) -> dict:
    return {"source": "mivolo", "faces": list(faces), "people_check": check, "people": list(people), **extra}


def face(age, **kw) -> dict:
    return {"age_estimate_years": age, "bbox": [0, 0, 10, 10], **kw}


def test_parse_age_years_rejects_non_finite_bool_and_negative() -> None:
    assert ADULT_AGE == 18.0
    assert parse_age_years(0) == 0.0
    assert parse_age_years(24.5) == 24.5
    for bad in (None, True, False, "25", -0.1, float("nan"), float("inf"), float("-inf"), 10**400):
        assert parse_age_years(bad) is None


@pytest.mark.parametrize("model", [AgeFace, AgePerson])
@pytest.mark.parametrize("years", [float("nan"), float("inf"), float("-inf"), -0.1])
def test_the_models_refuse_an_age_no_gate_can_compare(model: type[AgeFace | AgePerson], years: float) -> None:
    """A model built without the parser must not hold a NaN either: ``NaN < 18`` is ``False``."""
    with pytest.raises(ValidationError):
        model(age_estimate_years=years)
    assert model(age_estimate_years=0).age_estimate_years == 0.0


def test_the_youngest_face_or_body_counts() -> None:
    assert min_age_from_payload(answer([face(30.0), face(41.5)])) == 30.0
    body_only = {"bbox": [0, 0, 5, 9], "face_index": None, "age_estimate_years": 15.0}
    assert min_age_from_payload(answer([face(30.0)], [body_only])) == 15.0
    matched = {"bbox": [0, 0, 5, 9], "face_index": 0, "age_estimate_years": 17.0}
    assert min_age_from_payload(answer([face(30.0)], [matched])) == 17.0
    assert min_age_from_payload(answer([face(30.0)], [{**matched, "age_estimate_years": None}])) == 30.0
    assert min_age_from_payload(answer()) is None


@pytest.mark.parametrize("face_index", [None, 1, -1])
@pytest.mark.parametrize("ages", [[], [30.0]])
def test_a_person_of_unknown_age_is_not_nobody(ages: list[float], face_index: int | None) -> None:
    """``None`` means nobody was found, so a caller may let the image through; an unread person must not."""
    faces = [AgeFace(age_estimate_years=a) for a in ages]
    with pytest.raises(AgeUnavailable, match="without an age estimate"):
        AgeReading(faces=faces, people=[AgePerson(face_index=face_index)]).min_age()


def test_a_reading_built_directly_counts_a_matched_person_by_their_face() -> None:
    reading = AgeReading(faces=[AgeFace(age_estimate_years=30.0)], people=[AgePerson(face_index=0)])
    assert reading.min_age() == 30.0
    assert AgeReading().min_age() is None


def test_parse_age_payload_preserves_boxes_and_requires_them_when_asked() -> None:
    reading = parse_age_payload(
        answer(
            [face(28.0, bbox=[1, 2, 3, 4])],
            [
                {"bbox": [5, 6, 7, 8], "face_index": 0, "age_estimate_years": None},
                {"bbox": [9, 10, 11, 12], "face_index": None, "age_estimate_years": 22.0},
            ],
        ),
        require_bbox=True,
    )
    assert reading.faces[0].bbox == (1.0, 2.0, 3.0, 4.0)
    assert reading.people[0].face_index == 0
    assert reading.people[1].bbox == (9.0, 10.0, 11.0, 12.0)
    assert reading.min_age() == 22.0

    # Without require_bbox, a face missing bbox is still accepted for min_age.
    no_box = answer([{"age_estimate_years": 25.0}])
    assert parse_age_payload(no_box, require_bbox=False).min_age() == 25.0
    with pytest.raises(AgeUnavailable):
        parse_age_payload(no_box, require_bbox=True)

    # Unmatched person missing bbox fails when require_bbox=True.
    no_person_box = answer([], [{"face_index": None, "age_estimate_years": 25.0}])
    assert parse_age_payload(no_person_box, require_bbox=False).min_age() == 25.0
    with pytest.raises(AgeUnavailable):
        parse_age_payload(no_person_box, require_bbox=True)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"faces": "no"},
        {"faces": [], "people_check": "ok", "people": []},  # missing source fails closed
        answer(source="fairface"),
        answer(check="detection_failed", people_error="boom"),
        answer(check="body_ages_failed"),
        answer(check=None),
        {"source": "mivolo", "faces": [], "people_check": "ok"},
        answer(["junk"]),
        answer([face(None)]),
        answer([face(float("nan"))]),
        answer([face(True)]),
        answer([face(-3)]),
        answer([face(30.0)], [{"bbox": [0, 0, 1, 1], "face_index": None, "age_estimate_years": None}]),
        answer([face(30.0)], ["junk"]),
        answer([face(30.0)], [{"bbox": [0, 0, 1, 1], "face_index": 1, "age_estimate_years": None}]),
        answer([face(30.0)], [{"bbox": [0, 0, 1, 1], "face_index": -1, "age_estimate_years": None}]),
        answer([face(30.0)], [{"bbox": [0, 0, 1, 1], "face_index": "0", "age_estimate_years": None}]),
        answer([face(30.0)], [{"bbox": [0, 0, 1, 1], "face_index": 0.0, "age_estimate_years": None}]),
        answer([face(30.0)], [{"bbox": [0, 0, 1, 1], "face_index": False, "age_estimate_years": None}]),
        answer([], [{"bbox": [0, 0, 1, 1], "face_index": 0, "age_estimate_years": None}]),
    ],
)
def test_anything_that_cannot_vouch_is_unavailable(payload) -> None:
    with pytest.raises(AgeUnavailable):
        min_age_from_payload(payload)


class FakeFetch:
    def __init__(self, reply: net.Reply | Exception) -> None:
        self.reply = reply
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, **kw) -> net.Reply:
        self.calls.append((url, kw))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _reply(status: int, payload: object, url: str = "http://curator.internal:8101/faces?body=true") -> net.Reply:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return net.Reply(status=status, headers={}, body=body, url=url)


def test_age_client_posts_bytes_to_configured_host_only(monkeypatch) -> None:
    fake = FakeFetch(_reply(200, answer([face(25.0)])))
    monkeypatch.setattr(net, "fetch", fake)
    client = AgeClient("http://curator.internal:8101/")
    assert client.min_age(b"image-bytes") == 25.0
    url, kw = fake.calls[0]
    assert url == "http://curator.internal:8101/faces?body=true"
    assert kw["method"] == "POST" and kw["content"] == b"image-bytes"
    assert kw["allow_hosts"] == ("curator.internal:8101",)
    assert kw["timeout"] > 0 and kw["deadline"] > 0 and kw["max_redirects"] == 0 and kw["max_bytes"] > 0


@pytest.mark.parametrize(
    "reply",
    [
        _reply(503, {"detail": "MiVOLO missing"}),
        _reply(307, b""),
        _reply(200, b"<html>not json</html>"),
        _reply(200, {"faces": []}),
        net.UrlRefused("could not connect to curator.internal"),
        OSError("network down"),
    ],
)
def test_age_client_fails_closed(monkeypatch, reply) -> None:
    monkeypatch.setattr(net, "fetch", FakeFetch(reply))
    with pytest.raises(AgeUnavailable):
        AgeClient("http://curator.internal:8101").min_age(b"x")


def test_age_client_status(monkeypatch) -> None:
    client = AgeClient("http://curator.internal:8101")
    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": True})))
    assert client.status().available is True

    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": False})))
    st = client.status()
    assert not st.available and st.reason == "curator reports faces unavailable"

    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(503, {"faces": True})))
    st = client.status()
    assert not st.available and "HTTP 503" in (st.reason or "")

    monkeypatch.setattr(net, "fetch", FakeFetch(OSError("down")))
    st = client.status()
    assert not st.available and st.reason == "age check did not answer"


def test_age_client_url_validation() -> None:
    for bad in ("", "file:///etc/passwd", "curator:8101"):
        with pytest.raises(ModerationConfigError):
            AgeClient(bad)
    assert AgeClient("https://[::1]/")._allow == ("[::1]:443",)


@pytest.mark.parametrize(
    "url",
    ["http://user:hunter2/x@curator:8101", "http://curator:81o1", "http://curator:99999", "http://[::1"],
)
def test_client_refuses_a_malformed_url_without_quoting_it(url: str) -> None:
    with pytest.raises(ModerationConfigError) as caught:
        AgeClient(url)
    assert str(caught.value) == "the age check URL is malformed"
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_another_estimator_vouches_only_when_it_is_listed() -> None:
    payload = {**answer([face(25.0)]), "source": "newmodel"}
    with pytest.raises(AgeUnavailable):
        parse_age_payload(payload)
    assert min_age_from_payload(payload, sources=("mivolo", "newmodel")) == 25.0
    with pytest.raises(AgeUnavailable):
        min_age_from_payload(answer([face(25.0)]), sources=("newmodel",))


@pytest.mark.parametrize("source", [None, ["mivolo"], {"name": "mivolo"}])
def test_a_source_that_is_not_a_name_never_vouches(source) -> None:
    with pytest.raises(AgeUnavailable):
        parse_age_payload({**answer([face(25.0)]), "source": source})


@pytest.mark.parametrize("sources", [(), "mivolo", ("",), (None,)])
def test_sources_must_name_an_estimator(sources) -> None:
    with pytest.raises(ModerationConfigError):
        AgeClient("http://localhost:8101", sources=sources)


@pytest.mark.parametrize(
    ("url", "sent"),
    [("http://localhost:8101", "Bearer made-up-token"), ("http://curator.lan:8101", None)],
)
def test_the_curator_token_is_sent_but_not_in_the_clear(monkeypatch, url, sent) -> None:
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    monkeypatch.delenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", raising=False)
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", "made-up-token")
    seen: list[dict] = []

    def fake_fetch(target, **kwargs):
        seen.append(kwargs["headers"])
        raise net.UrlRefused("stop here")

    monkeypatch.setattr(net, "fetch", fake_fetch)
    with pytest.raises(AgeUnavailable):
        AgeClient(url).read(b"image")
    assert seen[0].get("Authorization") == sent


def test_age_client_rejects_url_credentials_and_string_token_env() -> None:
    with pytest.raises(ModerationConfigError):
        AgeClient("https://user:pass@curator.internal:8101")
    with pytest.raises(ModerationConfigError):
        AgeClient("https://curator.internal:8101", token_env="CURATOR_TOKEN")  # type: ignore[arg-type]
    assert AgeClient("https://curator.internal:8101", token_env=["CUSTOM_TOKEN"]).token_env == ("CUSTOM_TOKEN",)


def test_parse_age_payload_validates_sources_before_faces() -> None:
    with pytest.raises(ModerationConfigError):
        parse_age_payload({}, sources="mivolo")


# Made-up values. A line break inside one reaches the HTTP client, whose error quotes the whole header.
_UNSENDABLE_TOKENS = ["tökén", "made\nup", "made\rup", "made\x01up", "made\tup"]


@pytest.mark.parametrize("token", _UNSENDABLE_TOKENS)
def test_a_token_that_cannot_be_a_header_is_never_sent_or_shown(monkeypatch, token) -> None:
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", token)
    fake = FakeFetch(_reply(200, {}))
    monkeypatch.setattr(net, "fetch", fake)
    with pytest.raises(AgeUnavailable) as exc_info:
        AgeClient("http://localhost:8101").read(b"image")
    assert not fake.calls
    assert str(exc_info.value) == "the age check token is not printable ASCII"
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


@pytest.mark.parametrize("token", _UNSENDABLE_TOKENS)
@pytest.mark.parametrize("needs_token", [{}, {"api_token_required": True}, {"api_token_required": False}])
def test_status_unavailable_for_a_token_read_cannot_send(monkeypatch, needs_token, token) -> None:
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", token)
    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": True, **needs_token})))
    st = AgeClient("http://localhost:8101").status()
    assert not st.available
    assert st.reason == "the age check token is not printable ASCII"


def test_status_unavailable_when_token_missing_or_withheld(monkeypatch) -> None:
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    monkeypatch.delenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", raising=False)
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", "made-up-token")
    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": True})))

    st = AgeClient("http://curator.lan:8101").status()
    assert not st.available
    assert st.reason == "curator token is configured but will not be sent over plain http"

    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": True, "api_token_required": False})))
    st_open = AgeClient("http://curator.lan:8101").status()
    assert st_open.available

    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": True, "api_token_required": True})))
    assert AgeClient("https://curator.lan:8101").status().available  # needed, and sent over https

    monkeypatch.delenv("ARGUS_CURATOR_API_TOKEN", raising=False)
    monkeypatch.setattr(net, "fetch", FakeFetch(_reply(200, {"faces": True, "api_token_required": True})))
    st2 = AgeClient("https://curator.lan:8101").status()
    assert not st2.available
    assert st2.reason == "curator requires a token and none would be sent"


@pytest.mark.parametrize("value", ["Bearer secret ", " Bearer secret", "Bearer "])
def test_sendable_rejects_leading_or_trailing_spaces(monkeypatch, value: str) -> None:
    from argus_cortex.moderation import age  # noqa: PLC0415

    assert not age._sendable({"Authorization": value})
    monkeypatch.setattr(age, "peer_auth_headers", lambda *_args, **_kwargs: {"Authorization": value})
    fake = FakeFetch(_reply(200, {}))
    monkeypatch.setattr(net, "fetch", fake)
    with pytest.raises(AgeUnavailable) as exc_info:
        AgeClient("http://localhost:8101").read(b"image")
    assert not fake.calls
    assert str(exc_info.value) == "the age check token is not printable ASCII"
