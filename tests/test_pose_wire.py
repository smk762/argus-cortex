"""Body pose wire models (argus-puppet's contract) and their committed schema."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from argus_cortex.pose_wire import (
    NUM_KEYPOINTS,
    POSE_PARTS,
    PUPPET_VERSION,
    BarePose,
    PersonPose,
    PoseLibrary,
    PoseResult,
    PoseSetStats,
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
    with pytest.raises(ValidationError, match="outside"):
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
