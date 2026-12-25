"""Embedding spaces: one name for each model whose vectors the suite computes, stores or compares.

Vectors from different models are not comparable, and neither are vectors from two revisions of one model. A
768-d vector does not say which space it is in, so a stage that stores one stores the space's **name** beside it
(``EmbeddingSpace.name``, e.g. ``"openai-clip-vit-l-14"``), and a reader compares names before it compares vectors.
Don't write a Hugging Face repo id or any other free-text model string in that field: two spellings of one model, or
one spelling of two revisions, look comparable when they are not.

This module holds names and facts only: it loads no model, and imports nothing outside the standard library (no
torch, transformers or numpy). Each stage still loads its own model and should load the ``hf_revision`` its space
pins. A stage that needs embeddings computed for it should ask a service with one owner over HTTP, not load a
second copy.

**Adding a space** is additive: add an entry, with a pinned revision. **Changing** an entry's repo, revision,
dimension or normalisation changes the meaning of every vector already stored under its name, so don't: add a new
name instead. ``tests/test_embeddings.py`` pins each entry.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

EmbeddingInput = Literal["image", "text"]


class UnknownEmbeddingSpace(KeyError):
    """A name that is not in :data:`EMBEDDING_SPACES`."""

    def __str__(self) -> str:  # KeyError's repr-quoting would mangle the message
        return str(self.args[0]) if self.args else "unknown embedding space"


class EmbeddingMismatch(ValueError):
    """A vector that does not fit the space it claims to be in: the wrong length, or not unit length."""


@dataclass(frozen=True)
class EmbeddingSpace:
    """One embedding space: the model and revision that produces it, and what its vectors look like.

    ``inputs`` are what the model embeds into this space (a CLIP model's image and text towers share one). Vectors
    are compared by cosine similarity. When ``normalised`` is true, a stored vector is L2-normalised, so a dot product
    is the cosine and :func:`check_vector` checks the norm.
    """

    name: str
    hf_repo: str
    hf_revision: str
    dim: int
    licence: str
    inputs: frozenset[EmbeddingInput]
    normalised: bool = True

    def check_vector(self, vector: Iterable[float], *, tolerance: float = 1e-2) -> None:
        """Raise :class:`EmbeddingMismatch` unless *vector* has this space's length and, if normalised, unit length.

        The default *tolerance* allows for float16 storage. This catches a vector from another model of a different
        size, or one stored before normalising; it cannot tell two models of the same size apart, which is what the
        name stored beside the vector is for.
        """
        values = [float(v) for v in vector]
        if len(values) != self.dim:
            raise EmbeddingMismatch(f"{self.name} vectors have {self.dim} values, this one has {len(values)}")
        if not all(math.isfinite(v) for v in values):
            raise EmbeddingMismatch(f"a {self.name} vector holds a NaN or an infinity")
        if self.normalised:
            norm = math.sqrt(math.fsum(v * v for v in values))
            if abs(norm - 1.0) > tolerance:
                raise EmbeddingMismatch(f"{self.name} vectors are L2-normalised, this one has norm {norm:.4g}")


_OPENAI_CLIP_LICENCE = "MIT"  # openai/CLIP's licence, which covers the released weights
_BOTH: frozenset[EmbeddingInput] = frozenset({"image", "text"})

_SPACES = (
    # argus-quarry: PD12M publishes image vectors in this space, and quarry embeds its queries with the text tower.
    # argus-lens's caption embeddings use it too, so captions and quarry's images can be searched together.
    EmbeddingSpace(
        name="openai-clip-vit-l-14",
        hf_repo="openai/clip-vit-large-patch14",
        hf_revision="32bd64288804d66eefd0ccbe215aa642df71cc41",
        dim=768,
        licence=_OPENAI_CLIP_LICENCE,
        inputs=_BOTH,
    ),
    # argus-lens's RAM++ tag packs (fixed by the RAM++ checkpoint's text tower) and argus-proof's CLIPScore.
    EmbeddingSpace(
        name="openai-clip-vit-b-16",
        hf_repo="openai/clip-vit-base-patch16",
        hf_revision="57c216476eefef5ab752ec549e440a49ae4ae5f3",
        dim=512,
        licence=_OPENAI_CLIP_LICENCE,
        inputs=_BOTH,
    ),
    # argus-lens's evaluation metric.
    EmbeddingSpace(
        name="openai-clip-vit-b-32",
        hf_repo="openai/clip-vit-base-patch32",
        hf_revision="3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268",
        dim=512,
        licence=_OPENAI_CLIP_LICENCE,
        inputs=_BOTH,
    ),
    # argus-curator's semantic novelty, near-duplicate and likeness checks (its image tower, as ONNX). The name is
    # the one curator already uses.
    EmbeddingSpace(
        name="datacomp-xl-vit-l-14",
        hf_repo="laion/CLIP-ViT-L-14-DataComp.XL-s13B-b90K",
        hf_revision="84c9828e63dc9a9351d1fe637c346d4c1c4db341",
        dim=768,
        licence="MIT",
        inputs=_BOTH,
    ),
)

EMBEDDING_SPACES: Mapping[str, EmbeddingSpace] = MappingProxyType({s.name: s for s in _SPACES})
"""Every embedding space the suite names, by name. Read-only."""


def embedding_space(name: str) -> EmbeddingSpace:
    """The space called *name*; raises :class:`UnknownEmbeddingSpace` for any other string, a repo id included."""
    try:
        return EMBEDDING_SPACES[name]
    except (KeyError, TypeError):
        known = ", ".join(sorted(EMBEDDING_SPACES))
        raise UnknownEmbeddingSpace(f"unknown embedding space {name!r}; known: {known}") from None


def check_vector(space: str | EmbeddingSpace, vector: Iterable[float], *, tolerance: float = 1e-2) -> None:
    """:meth:`EmbeddingSpace.check_vector` by name: raise unless *vector* fits *space*."""
    resolved = space if isinstance(space, EmbeddingSpace) else embedding_space(space)
    resolved.check_vector(vector, tolerance=tolerance)


def comparable(a: str, b: str) -> bool:
    """Whether vectors stored under space names *a* and *b* can be compared: they name the same space.

    Both must be registered names; anything else raises :class:`UnknownEmbeddingSpace`, because a vector under an
    unregistered string can't be trusted to match anything.
    """
    return embedding_space(a) is embedding_space(b)


def unit_vector(vector: Iterable[float]) -> list[float]:
    """Scale *vector* to unit L2 length (a zero vector stays all zeros)."""
    values = [float(v) for v in vector]
    norm = math.sqrt(math.fsum(v * v for v in values))
    if norm <= 0.0:
        return [0.0] * len(values)
    return [v / norm for v in values]


def cosine_distance(a: Iterable[float], b: Iterable[float]) -> float:
    """Cosine distance ``1 - cos(a, b)`` in ``[0.0, 2.0]``, rounded to 4 decimal places.

    Neither vector needs to be unit length. Raises :class:`ValueError` when the vectors have different lengths.
    """
    va = unit_vector(a)
    vb = unit_vector(b)
    if len(va) != len(vb):
        raise ValueError(f"vectors have different lengths ({len(va)} vs {len(vb)})")
    dot = math.fsum(x * y for x, y in zip(va, vb, strict=True))
    return round(min(2.0, max(0.0, 1.0 - dot)), 4)
