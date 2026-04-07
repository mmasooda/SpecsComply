from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .util import sha256_file


PANEL_FAMILY_RE = re.compile(r'\b(4100ES|4010ES|4007ES)\b', re.I)
PROTOCOL_RE = re.compile(r'\b(MX|IDNET|IDNAC)\b', re.I)
MANUAL_HINTS = ('manual', 'guide', 'instruction', 'operating', 'programming', 'service part', 'operator', 'field wiring')


@dataclass
class CorpusDocumentPlan:
    canonical_id: str
    source_path: str
    title: str
    doc_kind: str
    family: str | None
    protocol_hint: str | None
    sha256: str
    relative_path: str

    def dict(self) -> dict:
        return asdict(self)


def build_corpus_plan(root: str | Path) -> list[CorpusDocumentPlan]:
    base = Path(root)
    plans: list[CorpusDocumentPlan] = []
    for pdf in sorted(base.rglob('*.pdf')):
        sha = sha256_file(pdf)
        title = pdf.stem
        family = _family_from_path(pdf)
        protocol_hint = _protocol_from_path(pdf)
        doc_kind = 'manual' if _is_manual(pdf) else 'datasheet'
        plans.append(
            CorpusDocumentPlan(
                canonical_id=f'docsrc-{sha[:16]}',
                source_path=str(pdf),
                title=title,
                doc_kind=doc_kind,
                family=family,
                protocol_hint=protocol_hint,
                sha256=sha,
                relative_path=str(pdf.relative_to(base)),
            )
        )
    return plans


def _is_manual(path: Path) -> bool:
    lowered = str(path).lower()
    return any(hint in lowered for hint in MANUAL_HINTS)


def _family_from_path(path: Path) -> str | None:
    match = PANEL_FAMILY_RE.search(str(path))
    return match.group(1).upper() if match else None


def _protocol_from_path(path: Path) -> str | None:
    match = PROTOCOL_RE.search(str(path))
    return match.group(1).upper() if match else None
