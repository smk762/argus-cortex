from __future__ import annotations

import dataclasses
import math
import subprocess
import sys

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

import argus_cortex
from argus_cortex.embeddings import (
    EMBEDDING_SPACES,
    EmbeddingMismatch,
    EmbeddingSpace,
    UnknownEmbeddingSpace,
    check_vector,
    comparable,
    embedding_space,
)

# Every stored vector's meaning depends on these. Changing one silently re-labels vectors already stored under its
# name: add a new space instead, then add it here.
PINNED = {
    "openai-clip-vit-l-14": ("openai/clip-vit-large-patch14", "32bd64288804d66eefd0ccbe215aa642df71cc41", 768, True),
    "openai-clip-vit-b-16": ("openai/clip-vit-base-patch16", "57c216476eefef5ab752ec549e440a49ae4ae5f3", 512, True),
    "openai-clip-vit-b-32": ("openai/clip-vit-base-patch32", "3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268", 512, True),
    "datacomp-xl-vit-l-14": (
        "laion/CLIP-ViT-L-14-DataComp.XL-s13B-b90K",
        "84c9828e63dc9a9351d1fe637c346d4c1c4db341",
        768,
        True,
    ),
}


def test_registered_spaces_are_pinned() -> None:
    got = {name: (s.hf_repo, s.hf_revision, s.dim, s.normalised) for name, s in EMBEDDING_SPACES.items()}
    assert got == PINNED


def test_every_space_is_well_formed() -> None:
    repos = [s.hf_repo for s in EMBEDDING_SPACES.values()]
    assert len(repos) == len(set(repos)), "two names for one model"
    for name, s in EMBEDDING_SPACES.items():
        assert s.name == name
        assert len(s.hf_revision) == 40 and all(c in "0123456789abcdef" for c in s.hf_revision), name
        assert s.dim > 0 and s.licence and s.inputs <= {"image", "text"} and s.inputs


def test_registry_and_spaces_are_read_only() -> None:
    with pytest.raises(TypeError):
        EMBEDDING_SPACES["mine"] = EMBEDDING_SPACES["openai-clip-vit-l-14"]  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        EMBEDDING_SPACES["openai-clip-vit-l-14"].dim = 512  # type: ignore[misc]


def test_lookup_by_name_and_never_by_repo_id() -> None:
    assert embedding_space("openai-clip-vit-l-14").hf_repo == "openai/clip-vit-large-patch14"
    for bad in ("openai/clip-vit-large-patch14", "OpenAI-CLIP-ViT-L-14", "", "nope"):
        with pytest.raises(UnknownEmbeddingSpace, match="known: datacomp-xl-vit-l-14") as err:
            embedding_space(bad)
        assert isinstance(err.value, KeyError)
    with pytest.raises(UnknownEmbeddingSpace):
        embedding_space(None)  # type: ignore[arg-type]


def test_comparable_only_within_one_space() -> None:
    assert comparable("openai-clip-vit-l-14", "openai-clip-vit-l-14")
    # Same dimension, different models: not comparable, which is what a length check alone would miss.
    assert not comparable("openai-clip-vit-l-14", "datacomp-xl-vit-l-14")
    assert not comparable("openai-clip-vit-b-16", "openai-clip-vit-b-32")
    with pytest.raises(UnknownEmbeddingSpace):
        comparable("openai-clip-vit-l-14", "openai/clip-vit-large-patch14")


def test_unit_vector_and_cosine_distance() -> None:
    from argus_cortex.embeddings import cosine_distance, unit_vector

    assert unit_vector([0.0, 0.0]) == [0.0, 0.0]
    u = unit_vector([3.0, 4.0])
    assert abs(u[0] - 0.6) < 1e-12 and abs(u[1] - 0.8) < 1e-12
    assert cosine_distance([3.0, 4.0], [6.0, 8.0]) == 0.0
    assert cosine_distance([1.0, 0.0], [0.0, 1.0]) == 1.0
    assert cosine_distance([1.0, 0.0], [-1.0, 0.0]) == 2.0
    assert cosine_distance([0.0, 0.0], [1.0, 0.0]) == 1.0
    with pytest.raises(ValueError, match="different lengths"):
        cosine_distance([1.0, 0.0], [1.0, 0.0, 0.0])


def _unit(dim: int) -> list[float]:
    return [1.0 / math.sqrt(dim)] * dim


def test_check_vector_accepts_a_unit_vector_of_the_right_length() -> None:
    check_vector("openai-clip-vit-l-14", _unit(768))
    check_vector(EMBEDDING_SPACES["openai-clip-vit-b-16"], iter(_unit(512)))


def test_check_vector_refuses_the_wrong_length() -> None:
    with pytest.raises(EmbeddingMismatch, match="768 values, this one has 512"):
        check_vector("openai-clip-vit-l-14", _unit(512))


def test_check_vector_refuses_an_unnormalised_or_non_finite_vector() -> None:
    with pytest.raises(EmbeddingMismatch, match="norm 2"):
        check_vector("openai-clip-vit-b-32", [2 * v for v in _unit(512)])
    with pytest.raises(EmbeddingMismatch, match="NaN"):
        check_vector("openai-clip-vit-b-32", [math.nan, *_unit(511)])


def test_an_unnormalised_space_skips_the_norm_check() -> None:
    raw = EmbeddingSpace("raw", "x/y", "0" * 40, 2, "MIT", frozenset({"image"}), normalised=False)
    raw.check_vector([3.0, 4.0])


@given(st.lists(st.floats(-1e3, 1e3), min_size=1, max_size=64))
def test_any_vector_normalised_to_the_space_length_passes(seed: list[float]) -> None:
    space = EMBEDDING_SPACES["openai-clip-vit-b-16"]
    v = (seed * space.dim)[: space.dim]
    norm = math.sqrt(math.fsum(x * x for x in v))
    assume(norm > 1e-6)
    space.check_vector([x / norm for x in v])


def test_importing_the_registry_loads_no_model_library() -> None:
    code = (
        "import sys, argus_cortex.embeddings; "
        "print(','.join(m for m in ('torch', 'transformers', 'numpy', 'open_clip') if m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout.strip()
    assert out == ""


def test_exported_at_the_top_level() -> None:
    for name in ("EmbeddingSpace", "EMBEDDING_SPACES", "embedding_space", "UnknownEmbeddingSpace"):
        assert name in argus_cortex.__all__
