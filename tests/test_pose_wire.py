"""Body pose wire models (argus-puppet's contract) and their committed schema."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from argus_cortex import pose_wire
from argus_cortex.pose_wire import (
    NUM_KEYPOINTS,
    POSE_PARTS,
    PUPPET_VERSION,
    AdherenceMatch,
    BarePose,
    DistanceQuantiles,
    ImageOutcome,
    PersonPose,
    PoseAdherence,
    PoseLibrary,
    PoseLibraryEntry,
    PoseResult,
    PoseSetComparison,
    PoseSetItem,
    PoseSetSource,
    PoseSetStats,
    ScanRequest,
    StatsRequest,
    pose_schema,
)
from argus_cortex.wire import VersionError

ROOT = Path(__file__).resolve().parents[1]
SHA = "0" * 64
MODEL = {"name": "m", "sha256": SHA, "license": "Apache-2.0", "bytes": 1}
ESTIMATOR = {
    "name": "topdown",
    "detector": MODEL,
    "pose": MODEL,
    "provider": "CPUExecutionProvider",
    "package_version": "0.0.0",
    "det_threshold": 0.3,
    "nms_iou": 0.45,
}


def _person(primary: bool = False) -> dict:
    kp = np.zeros((NUM_KEYPOINTS, 3))
    kp[:17] = [10.0, 20.0, 0.9]
    return PersonPose.from_array(kp, bbox=(0, 0, 50, 100), det_score=0.8, primary=primary).model_dump(mode="json")


def _result(**over: object) -> dict:
    doc = {"image": "a.jpg", "image_sha256": SHA, "width": 64, "height": 128, "estimator": ESTIMATOR}
    return doc | {"people": [_person(primary=True)], "primary": 0} | over


def test_committed_schema_is_current() -> None:
    path = ROOT / "puppet-wire-schema.json"
    assert path.read_text(encoding="utf-8") == pose_schema(), "puppet-wire-schema.json is stale: run make schema"


def test_importing_the_module_loads_no_numpy() -> None:
    code = "import sys, argus_cortex.pose_wire; print('numpy' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout.strip() == (
        "False"
    )


def test_parts_tile_the_layout() -> None:
    edges = sorted(POSE_PARTS.values())
    assert edges[0][0] == 0 and edges[-1][1] == NUM_KEYPOINTS
    assert all(a[1] == b[0] for a, b in zip(edges, edges[1:], strict=False))


def test_from_array_scores_each_part_and_clears_unplaced_points() -> None:
    kp = np.zeros((NUM_KEYPOINTS, 3))
    kp[:17, 2] = 1.0
    kp[17] = [np.nan, 5.0, 0.7]
    person = PersonPose.from_array(kp, bbox=(0, 0, 1, 1), det_score=1.5)
    assert person.part_scores.body == 1.0 and person.part_scores.face == 0.0
    assert person.keypoints[17] == (0.0, 0.0, 0.0)
    assert person.det_score == 1.0
    assert person.keypoints_array().shape == (NUM_KEYPOINTS, 3)


@pytest.mark.parametrize(("raw", "want"), [(float("nan"), 0.0), (float("inf"), 1.0), (float("-inf"), 0.0)])
def test_from_array_clamps_a_non_finite_detector_score(raw: float, want: float) -> None:
    person = PersonPose.from_array(np.zeros((NUM_KEYPOINTS, 3)), bbox=(0, 0, 1, 1), det_score=raw)
    assert person.det_score == want


def test_a_result_round_trips_and_stamps_the_version() -> None:
    result = PoseResult.model_validate(_result())
    assert result.puppet_version == PUPPET_VERSION
    assert result.primary_person is result.people[0]
    assert PoseResult.model_validate_json(result.model_dump_json()) == result


def test_a_later_minor_reads_and_another_major_is_refused() -> None:
    assert PoseResult.model_validate(_result(puppet_version="1.99", later_field=1)).puppet_version == "1.99"
    with pytest.raises((VersionError, ValidationError)):
        PoseResult.model_validate(_result(puppet_version="2.0"))


def test_primary_must_agree_with_the_flagged_person() -> None:
    with pytest.raises(ValidationError, match="flagged primary"):
        PoseResult.model_validate(_result(primary=None))


def test_keypoints_are_exactly_133_finite_points_scored_in_unit_range() -> None:
    person = _person()
    with pytest.raises(ValidationError):
        PoseResult.model_validate(_result(people=[person | {"keypoints": person["keypoints"][:-1]}], primary=None))
    bad = [list(p) for p in person["keypoints"]]
    bad[0][2] = 1.5
    # Field(ge/le) on _Score refuses first; _check_keypoints would say "outside [0, 1]".
    with pytest.raises(ValidationError, match="less than or equal to 1|outside"):
        PoseResult.model_validate(_result(people=[person | {"keypoints": bad}], primary=None))


def test_a_bare_pose_is_one_person_or_several() -> None:
    one = [(1.0, 2.0, 0.5)] * NUM_KEYPOINTS
    assert len(BarePose(keypoints=one, width=8, height=8).people()) == 1
    assert len(BarePose(keypoints=[one, one], width=8, height=8).people()) == 2


def test_set_stats_counts_must_agree() -> None:
    doc = {
        "count": 2,
        "usable": 1,
        "unusable_reasons": {"no_person": 1},
        "comparable_pairs": 0,
        "comparable_share": 0.0,
        "diversity": 0.0,
        "mean_pairwise_distance": 0.0,
        "cluster_count": 0,
        "largest_cluster_share": 0.0,
        "params": {},
    }
    assert PoseSetStats.model_validate(doc).unusable_reasons == {"no_person": 1}
    with pytest.raises(ValidationError, match="unusable_reasons"):
        PoseSetStats.model_validate(doc | {"unusable_reasons": {"no_person": 2}})


def test_library_entry_ids_are_unique() -> None:
    entry = {"id": "a", "source_image": "a.jpg", "source_sha256": SHA, "width": 8, "height": 8}
    entry["keypoints"] = [(1.0, 1.0, 1.0)] * NUM_KEYPOINTS
    with pytest.raises(ValidationError, match="duplicate"):
        PoseLibrary.model_validate({"entries": [entry, entry]})


_STATS = {
    "count": 3,
    "usable": 1,
    "comparable_pairs": 0,
    "comparable_share": 0.0,
    "diversity": 0.0,
    "mean_pairwise_distance": 0.0,
    "cluster_count": 0,
    "largest_cluster_share": 0.0,
    "params": {},
}


def test_diversity_is_zero_without_a_comparable_pair() -> None:
    """diversity and mean_pairwise_distance are 0 under 2 usable poses or with no comparable pair."""
    with pytest.raises(ValidationError, match="diversity"):
        PoseSetStats.model_validate(_STATS | {"diversity": 0.5})
    with pytest.raises(ValidationError, match="diversity"):
        PoseSetStats.model_validate(_STATS | {"count": 2, "usable": 2, "mean_pairwise_distance": 1.5})
    assert PoseSetStats.model_validate(_STATS).diversity == 0.0


def test_a_pre_1_2_payload_with_unusable_images_still_reads() -> None:
    # Before puppet_version 1.2 there were no reasons: an empty map with unusable images is not a miscount,
    # and a leftover / ignored reasons map must not reject the payload either.
    old = PoseSetStats.model_validate(_STATS | {"puppet_version": "1.1"})
    assert old.unusable_reasons == {} and old.count - old.usable == 2
    leftover = PoseSetStats.model_validate(_STATS | {"puppet_version": "1.1", "unusable_reasons": {"no_person": 99}})
    assert leftover.unusable_reasons == {"no_person": 99}
    with pytest.raises(ValidationError, match="unusable_reasons"):
        PoseSetStats.model_validate(_STATS | {"puppet_version": "1.2", "unusable_reasons": {"no_person": 99}})


def test_an_unusable_item_names_its_reason_from_1_2() -> None:
    """unusable_reason is null only when usable, or in a payload from before 1.2 (when the field did not exist)."""
    silent = {"image": "b", "usable": False}
    doc = _STATS | {
        "count": 2,
        "unusable_reasons": {},
        "items": [{"image": "a", "usable": True, "cluster": 0, "xy": (0, 0)}, silent],
    }
    assert PoseSetStats.model_validate(doc | {"puppet_version": "1.1"}).items[1].unusable_reason is None
    with pytest.raises(ValidationError, match="needs its unusable_reason"):
        PoseSetStats.model_validate(doc)
    with pytest.raises(ValidationError, match="needs its unusable_reason"):
        PoseSetStats.model_validate(doc | {"puppet_version": "1.2"})
    named = dict(
        doc, unusable_reasons={"no_person": 1}, items=[doc["items"][0], silent | {"unusable_reason": "no_person"}]
    )
    assert PoseSetStats.model_validate(named).items[1].unusable_reason == "no_person"


def test_a_reason_count_is_never_negative() -> None:
    with pytest.raises(ValidationError, match="greater than or equal to 0"):
        PoseSetStats.model_validate(_STATS | {"unusable_reasons": {"no_person": 5, "scale_too_small": -3}})


@pytest.mark.parametrize(
    "path",
    [
        "../x.jpg",
        "a/../../x.jpg",
        "/etc/passwd",
        "C:/x.jpg",
        "c:x.jpg",
        "..\\x.jpg",
        "\\\\host\\share\\x.jpg",
        "a\x00b.jpg",
    ],
)
def test_a_path_field_refuses_anything_outside_its_root(path: str) -> None:
    keypoints = [(1.0, 1.0, 1.0)] * NUM_KEYPOINTS
    entry = {"id": "a", "source_sha256": SHA, "width": 8, "height": 8, "keypoints": keypoints}
    with pytest.raises(ValidationError, match="relative path"):
        PoseResult.model_validate(_result(image=path))
    with pytest.raises(ValidationError, match="relative path"):
        ImageOutcome.model_validate({"image": path, "status": "written"})
    with pytest.raises(ValidationError, match="relative path"):
        PoseLibraryEntry.model_validate(entry | {"source_image": path})
    with pytest.raises(ValidationError, match="relative path"):
        ScanRequest(path=path)
    with pytest.raises(ValidationError, match="relative path"):
        PoseSetSource(path=path)


@pytest.mark.parametrize("path", ["a.jpg", "set/sub/a b.jpg", "", ".", "a..b.jpg", "...", "./a.jpg"])
def test_a_relative_path_passes(path: str) -> None:
    assert PoseResult.model_validate(_result(image=path)).image == path
    assert ScanRequest(path=path).path == path


def test_cluster_and_xy_are_set_exactly_when_usable() -> None:
    assert PoseSetItem(image="a", usable=True, cluster=0, xy=(0.0, 1.0)).cluster == 0
    assert PoseSetItem(image="a", usable=False, unusable_reason="no_person").xy is None
    for bad in (
        {"usable": True},
        {"usable": True, "cluster": 0},
        {"usable": True, "xy": (0.0, 0.0)},
        {"usable": False, "cluster": 3},
        {"usable": False, "xy": (0.0, 0.0)},
    ):
        with pytest.raises(ValidationError, match="cluster and xy"):
            PoseSetItem(image="a", **bad)


def test_quantiles_are_ordered_and_finite() -> None:
    assert DistanceQuantiles(n=4, p01=0.1, p10=0.1, p50=0.2, p90=0.3).p50 == 0.2
    for bad in (
        {"p01": 0.3, "p10": 0.1, "p50": 0.2, "p90": 0.4},  # p01 > p10
        {"p01": 0.1, "p10": 0.3, "p50": 0.2, "p90": 0.4},  # p10 > p50
        {"p01": 0.1, "p10": 0.2, "p50": 0.5, "p90": 0.4},  # p50 > p90
    ):
        with pytest.raises(ValidationError, match=r"p01 <= p10 <= p50 <= p90, got \(" + str(bad["p01"])):
            DistanceQuantiles(n=4, **bad)
    with pytest.raises(ValidationError, match="finite"):
        DistanceQuantiles(n=4, p01=0.1, p10=0.2, p50=0.3, p90=float("inf"))


_QUANTILES = {"n": 1, "p01": 0.02, "p10": 0.02, "p50": 0.02, "p90": 0.02}


def _comparison(**over: object) -> dict:
    """One output, close to one of three reference poses whose own leave-one-out baseline is never close."""
    doc = {
        "output_count": 1,
        "matched_count": 1,
        "reference_count": 3,
        "matches": [{"image": "o.png", "nearest": "r.png", "distance": 0.02, "shared_joints": 12, "close": True}],
        "close_eligible": 1,
        "close_share": 1.0,
        "baseline_eligible": 3,
        "baseline_close_share": 0.0,
        "close_excess": 1.0,
        "output_nn_distance": _QUANTILES,
        "reference_nn_distance": _QUANTILES | {"n": 3, "p90": 0.3},
        "threshold": 0.04,
        "coverage_divergence": 0.0,
        "params": {},
    }
    return doc | over


def test_output_unusable_reasons_must_agree_even_when_the_dict_is_empty() -> None:
    """An empty summary cannot hide matches that carry unusable_reason (the check is bidirectional)."""
    unusable = {
        "image": "bad.png",
        "nearest": None,
        "distance": None,
        "shared_joints": None,
        "close": False,
        "unusable_reason": "no_person",
    }
    with pytest.raises(ValidationError, match="output_unusable_reasons disagrees"):
        PoseSetComparison.model_validate(
            _comparison(
                matches=[unusable],
                output_count=1,
                matched_count=0,
                close_eligible=0,
                close_share=0.0,
                close_excess=0.0,
                output_nn_distance=None,
                output_unusable_reasons={},
            )
        )
    ok = PoseSetComparison.model_validate(
        _comparison(
            matches=[unusable],
            output_count=1,
            matched_count=0,
            close_eligible=0,
            close_share=0.0,
            close_excess=0.0,
            output_nn_distance=None,
            output_unusable_reasons={"no_person": 1},
        )
    )
    assert ok.output_unusable_reasons == {"no_person": 1}


def test_close_excess_agrees_with_close_share_and_baseline() -> None:
    pos = PoseSetComparison.model_validate(_comparison(close_share=0.7, baseline_close_share=0.25, close_excess=0.45))
    assert pos.close_excess == 0.45
    clamped = PoseSetComparison.model_validate(_comparison(close_share=0.2, baseline_close_share=0.5, close_excess=0.0))
    assert clamped.close_excess == 0.0
    for bad in (
        {"close_share": 0.7, "baseline_close_share": 0.25, "close_excess": 0.9},
        {"close_share": 0.2, "baseline_close_share": 0.5, "close_excess": 0.3},
        {"close_share": 0.5, "baseline_close_share": 0.5, "close_excess": 0.1},
    ):
        with pytest.raises(ValidationError, match="close_excess"):
            PoseSetComparison.model_validate(_comparison(**bad))


def test_nearest_distance_quantiles_are_null_exactly_when_nothing_was_eligible() -> None:
    assert PoseSetComparison.model_validate(_comparison()).output_nn_distance is not None
    far = {"image": "o.png", "nearest": "r.png", "distance": 0.5, "shared_joints": 6, "close": False}
    none_eligible = _comparison(
        matches=[far], close_eligible=0, close_share=0.0, close_excess=0.0, output_nn_distance=None
    )
    assert PoseSetComparison.model_validate(none_eligible).output_nn_distance is None
    no_baseline = _comparison(
        baseline_eligible=0, baseline_close_share=None, close_excess=None, reference_nn_distance=None
    )
    assert PoseSetComparison.model_validate(no_baseline).reference_nn_distance is None
    for bad, why in (
        ({"output_nn_distance": None}, "output_nn_distance is null exactly"),
        (dict(none_eligible, output_nn_distance=_QUANTILES), "output_nn_distance is null exactly"),
        ({"reference_nn_distance": None}, "reference_nn_distance is null exactly"),
        (dict(no_baseline, reference_nn_distance=_QUANTILES), "reference_nn_distance is null exactly"),
    ):
        with pytest.raises(ValidationError, match=why):
            PoseSetComparison.model_validate(_comparison() | bad)


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_a_distance_or_threshold_is_a_finite_number(value: float) -> None:
    """An infinite threshold would make every matched person close, so adheres could hold for any pose."""
    with pytest.raises(ValidationError, match="finite number"):
        PoseAdherence.model_validate(_adherence(threshold=value))
    for field in ("distance", "mean_distance"):
        with pytest.raises(ValidationError, match="finite number"):
            PoseAdherence.model_validate(_adherence(**{field: value}))
    match = {"target": 0, "output": 0, "distance": 0.1, "shared_joints": 12, "close": True}
    for field in ("distance", "mirrored_distance"):
        with pytest.raises(ValidationError, match="finite number"):
            AdherenceMatch.model_validate(match | {field: value})
    with pytest.raises(ValidationError, match="finite number"):
        PoseSetComparison.model_validate(_comparison(threshold=value))
    with pytest.raises(ValidationError, match="finite number"):
        PoseSetComparison.model_validate(_comparison(matches=[_comparison()["matches"][0] | {"distance": value}]))


def test_an_adherence_match_is_close_or_mirrored_and_its_mirror_distance_agrees() -> None:
    matched = {"target": 0, "output": 1, "distance": 0.5, "shared_joints": 12}
    assert AdherenceMatch(**matched, mirrored_distance=0.1, close=False, mirrored=True).mirrored
    assert AdherenceMatch(**matched, mirrored_distance=None, close=True).close
    with pytest.raises(ValidationError, match="never both"):
        AdherenceMatch(**matched, mirrored_distance=0.1, close=True, mirrored=True)
    with pytest.raises(ValidationError, match="needs its mirrored_distance"):
        AdherenceMatch(**matched, close=False, mirrored=True)
    with pytest.raises(ValidationError, match="no mirrored_distance"):
        AdherenceMatch(target=0, mirrored_distance=1.0, close=False)


def test_an_unusable_target_person_has_no_matched_output() -> None:
    with pytest.raises(ValidationError, match="unusable target person"):
        AdherenceMatch(target=0, output=0, distance=0.1, shared_joints=12, close=True, unusable_reason="no_person")


def _adherence(**over: object) -> dict:
    """Two target people: the first held within the threshold, the second unusable (what puppet's adherence emits)."""
    doc = {
        "adheres": True,
        "threshold": 0.25,
        "primary_only": False,
        "target_people": 2,
        "output_people": 1,
        "comparable": 1,
        "matched": 1,
        "close": 1,
        "distance": 0.1,
        "mean_distance": 0.1,
        "matches": [
            {"target": 0, "output": 0, "distance": 0.1, "mirrored_distance": 0.4, "shared_joints": 12, "close": True},
            {"target": 1, "close": False, "unusable_reason": "too_few_joints"},
        ],
    }
    return doc | over


def test_an_adherence_verdict_agrees_with_its_counts_and_matches() -> None:
    assert PoseAdherence.model_validate(_adherence()).adheres
    nothing = {"target": 0, "close": False, "unusable_reason": "no_person"}
    empty = _adherence(
        adheres=False,
        target_people=1,
        comparable=0,
        matched=0,
        close=0,
        distance=None,
        mean_distance=None,
        matches=[nothing],
    )
    assert not PoseAdherence.model_validate(empty).adheres
    for bad, why in (
        ({"adheres": False}, "adheres means"),
        (dict(empty, adheres=True), "adheres means"),
        ({"close": 2}, "close <= matched"),
        ({"comparable": 2}, "comparable disagrees"),
        ({"target_people": 3}, "3 target people"),
        ({"close": 0, "adheres": False}, "matched and close disagree"),
        ({"distance": None}, "null exactly when nothing matched"),
        (dict(empty, distance=0.3), "null exactly when nothing matched"),
        ({"threshold": 0.05}, "close disagrees with distance"),
        ({"distance": 0.05}, "not the largest matched distance"),
        ({"mean_distance": 0.2}, "not the mean matched distance"),
    ):
        with pytest.raises(ValidationError, match=why):
            PoseAdherence.model_validate(_adherence() | bad)
    with pytest.raises(ValidationError, match="exceed output_people"):
        PoseAdherence.model_validate(_adherence(output_people=0))
    outside = _adherence(output_people=2)
    outside["matches"][0]["output"] = 3
    with pytest.raises(ValidationError, match="outside output_people"):
        PoseAdherence.model_validate(outside)
    shared = _adherence(output_people=2, comparable=2, matched=2, close=2, distance=0.2, mean_distance=0.15)
    shared["matches"] = [
        shared["matches"][0],
        {"target": 1, "output": 0, "distance": 0.2, "shared_joints": 12, "close": True},
    ]
    with pytest.raises(ValidationError, match="same output person"):
        PoseAdherence.model_validate(shared)


def test_mirrored_agrees_with_the_threshold() -> None:
    held_flipped = {"target": 0, "output": 0, "distance": 0.5, "mirrored_distance": 0.1, "shared_joints": 12}
    doc = _adherence(adheres=False, close=0, distance=0.5, mean_distance=0.5)
    ok = doc | {"matches": [held_flipped | {"close": False, "mirrored": True}, doc["matches"][1]]}
    assert PoseAdherence.model_validate(ok).matches[0].mirrored
    missed = doc | {"matches": [held_flipped | {"close": False, "mirrored": False}, doc["matches"][1]]}
    with pytest.raises(ValidationError, match="mirrored disagrees"):
        PoseAdherence.model_validate(missed)
    # close is the as-posed distance (0.5) against the threshold, so it stays False while the mirror image holds.
    # A mirror image that is not within the threshold either is not mirrored.
    too_far = held_flipped | {"mirrored_distance": 0.3, "close": False, "mirrored": True}
    with pytest.raises(ValidationError, match="mirrored disagrees"):
        PoseAdherence.model_validate(doc | {"matches": [too_far, doc["matches"][1]]})


def test_distance_and_mean_distance_summarise_the_matched_distances() -> None:
    second = {"target": 1, "output": 1, "distance": 0.2, "shared_joints": 12, "close": True}
    doc = _adherence(output_people=2, comparable=2, matched=2, close=2, distance=0.2, mean_distance=0.15)
    doc["matches"] = [doc["matches"][0], second]
    assert PoseAdherence.model_validate(doc).mean_distance == 0.15
    for bad in ({"distance": 0.1}, {"mean_distance": 0.2}, {"distance": 0.1, "mean_distance": 0.3}):
        with pytest.raises(ValidationError, match="matched distance"):
            PoseAdherence.model_validate(doc | bad)


_JSON_TYPES = {"array": list, "string": str, "object": dict, "boolean": bool, "null": type(None)}


def _one_of_matches(schema: dict, doc: dict) -> int:
    """How many of *schema*'s oneOf branches *doc* satisfies. It reads ``required`` and each property's ``type``,
    and fails on any other keyword or type, so a schema change cannot quietly turn a branch into a match."""

    def holds(branch: dict) -> bool:
        # Raised, not asserted: python -O strips an assert, and the helper would then count a partial check.
        if not set(branch) <= {"required", "properties"}:
            raise AssertionError(f"_one_of_matches cannot check {sorted(branch)}")
        if not all(k in doc for k in branch.get("required", [])):
            return False
        for k, v in branch.get("properties", {}).items():
            if set(v) != {"type"} or v["type"] not in _JSON_TYPES:
                raise AssertionError(f"_one_of_matches cannot check {k}: {v}")
            if k in doc and not isinstance(doc[k], _JSON_TYPES[v["type"]]):  # an absent optional property passes
                return False
        return True

    return sum(holds(b) for b in schema["oneOf"])


def test_one_of_matches_skips_an_absent_optional_property_and_refuses_what_it_cannot_check() -> None:
    branch = {"required": ["a"], "properties": {"a": {"type": "string"}, "b": {"type": "array"}}}
    assert _one_of_matches({"oneOf": [branch]}, {"a": "x"}) == 1
    assert _one_of_matches({"oneOf": [branch]}, {"a": "x", "b": "not a list"}) == 0
    with pytest.raises(AssertionError, match="cannot check"):
        _one_of_matches({"oneOf": [{"properties": {"n": {"type": "integer"}}}]}, {"n": 1})
    with pytest.raises(AssertionError, match="cannot check"):
        _one_of_matches({"oneOf": [{"required": ["a"], "minProperties": 1}]}, {"a": 1})


def test_the_schema_bounds_a_keypoint_score_as_the_validator_does() -> None:
    """A reader that validates with the committed schema alone refuses the score 1.5 the models refuse."""
    found = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if len(node.get("prefixItems", [])) == 3:
                found.append(node["prefixItems"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads((ROOT / "puppet-wire-schema.json").read_text(encoding="utf-8")))
    assert found, "no keypoint triple in the schema"
    for x, y, score in found:
        assert (score.get("minimum"), score.get("maximum")) == (0.0, 1.0)
        assert "minimum" not in x and "maximum" not in x
        assert "minimum" not in y and "maximum" not in y  # coordinates are pixels, not bounded


@pytest.mark.parametrize(
    "doc", [{}, {"path": "set"}, {"results": []}, {"path": "set", "results": []}, {"path": None, "results": []}]
)
def test_the_schema_states_exactly_one_source_as_the_validator_does(doc: dict) -> None:
    defs = json.loads(pose_schema())["$defs"]
    for model in (PoseSetSource, StatsRequest):
        try:
            model.model_validate(doc)
            accepted = True
        except ValidationError:
            accepted = False
        assert (_one_of_matches(defs[model.__name__], doc) == 1) == accepted


def test_people_are_ordered_largest_first() -> None:
    big, small = _person(primary=True), _person() | {"bbox": [0, 0, 5, 10]}
    assert len(PoseResult.model_validate(_result(people=[big, small])).people) == 2
    with pytest.raises(ValidationError, match="largest first"):
        PoseResult.model_validate(_result(people=[small, big], primary=1))


@pytest.mark.parametrize("field", ["comparable_share", "largest_cluster_share"])
def test_a_ratio_that_contradicts_its_counts_is_refused(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        PoseSetStats.model_validate(_STATS | {field: 0.9})


def test_a_bare_major_version_reads_as_its_first_minor() -> None:
    assert pose_wire._since("2", (2, 0))
    assert not pose_wire._since("1", (1, 2))
