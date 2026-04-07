from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass
class VisualRetrievalHit:
    page_image_path: str
    score: float
    label: str | None = None
    bbox_norm: list[float] | None = None


class VisualRetriever:
    """Interface for optional visual page retrieval.

    This package does not bundle ColPali/ColQwen inference. Instead it defines a clean
    adapter interface so you can attach a local visual retriever later without changing
    the compliance engine.
    """

    def index_pages(self, image_paths: Iterable[str]) -> None:  # pragma: no cover - adapter hook
        raise NotImplementedError

    def search(self, query: str, top_k: int = 5) -> list[VisualRetrievalHit]:  # pragma: no cover - adapter hook
        raise NotImplementedError


class NullVisualRetriever(VisualRetriever):
    def index_pages(self, image_paths: Iterable[str]) -> None:
        return None

    def search(self, query: str, top_k: int = 5) -> list[VisualRetrievalHit]:
        return []


@dataclass
class NumericWitnessRequest:
    image_path: str
    bbox_norm: list[float]
    prompt: str


@dataclass
class NumericWitnessResult:
    value: str
    confidence: float
    notes: str = ''


class NumericWitness:
    """Adapter hook for a local VLM / agentic extractor.

    Use this only as a visual evidence sidecar after deterministic retrieval and anchor
    selection. Do not use it to decide protocol-family compatibility or host-panel rules.
    """

    def extract(self, request: NumericWitnessRequest) -> NumericWitnessResult:  # pragma: no cover - adapter hook
        raise NotImplementedError
