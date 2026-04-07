from __future__ import annotations

import abc
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from .util import normalize_space, token_estimate, split_sentences

PROSE_TARGET = 180
PROSE_MAX = 260
TABLE_ROW_MAX = 120
MANUAL_MAX = 320


@dataclass
class ChunkUnit:
    chunk_type: str
    heading: Optional[str]
    text: str
    token_estimate: int
    part_number_refs: list[str]
    protocol_tags: list[str]
    bbox_json: str | None = None
    metadata: dict | None = None


PART_RE = re.compile(r'\b(?:\d{4}-\d{4}|\d{4}ES|[A-Z]{1,6}\d{0,4}-[A-Z0-9]{2,6}|[A-Z0-9]{2,8}ES)\b')


class ChunkBoundaryRefiner(abc.ABC):
    @abc.abstractmethod
    def refine(self, chunks: list[ChunkUnit], doc_kind: str) -> list[ChunkUnit]:
        raise NotImplementedError


class NoOpBoundaryRefiner(ChunkBoundaryRefiner):
    def refine(self, chunks: list[ChunkUnit], doc_kind: str) -> list[ChunkUnit]:
        return chunks


class LocalLLMBoundaryRefiner(ChunkBoundaryRefiner):
    """Optional hook for a local model.

    The package does not force model usage because deterministic layout-first chunking is
    safer for compliance. This adapter intentionally defaults to a no-op contract unless the
    user subclasses it or overrides `call_model`.
    """

    def call_model(self, text: str, doc_kind: str) -> list[str]:
        return [text]

    def refine(self, chunks: list[ChunkUnit], doc_kind: str) -> list[ChunkUnit]:
        refined: list[ChunkUnit] = []
        for chunk in chunks:
            pieces = self.call_model(chunk.text, doc_kind)
            if len(pieces) <= 1:
                refined.append(chunk)
                continue
            for piece in pieces:
                piece = normalize_space(piece)
                if piece:
                    refined.append(ChunkUnit(chunk_type=chunk.chunk_type, heading=chunk.heading, text=piece, token_estimate=token_estimate(piece), part_number_refs=list(chunk.part_number_refs), protocol_tags=list(chunk.protocol_tags), bbox_json=chunk.bbox_json, metadata=chunk.metadata or {}))
        return refined


def chunk_markdown(text: str, doc_kind: str, refiner: ChunkBoundaryRefiner | None = None) -> list[ChunkUnit]:
    refiner = refiner or NoOpBoundaryRefiner()
    lines = [ln.rstrip() for ln in (text or '').splitlines()]
    chunks: list[ChunkUnit] = []
    i = 0
    heading: str | None = None
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if _is_heading(line):
            heading = normalize_space(line)
            i += 1
            continue
        if _looks_like_markdown_table_line(line):
            table_lines: list[str] = []
            while i < len(lines) and _looks_like_markdown_table_line(lines[i].strip()):
                table_lines.append(lines[i].strip())
                i += 1
            chunks.extend(_chunk_table(table_lines, heading))
            continue
        if _looks_like_bullet(line):
            bullet_text = re.sub(r'^[-*•]\s+|^\d+[\.)]\s+', '', line).strip()
            chunks.append(_make_chunk('bullet', heading, bullet_text))
            i += 1
            continue
        para_lines = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not _is_heading(lines[i].strip()) and not _looks_like_markdown_table_line(lines[i].strip()) and not _looks_like_bullet(lines[i].strip()):
            para_lines.append(lines[i].strip())
            i += 1
        paragraph = normalize_space(' '.join(para_lines))
        chunks.extend(_chunk_paragraph(paragraph, heading, doc_kind))
    return refiner.refine(chunks, doc_kind)


def _chunk_paragraph(text: str, heading: str | None, doc_kind: str) -> list[ChunkUnit]:
    max_tokens = MANUAL_MAX if doc_kind in {'manual', 'datasheet'} else PROSE_MAX
    if doc_kind == 'specgen':
        return [_make_chunk('specgen_paragraph', heading, text)]
    if token_estimate(text) <= max_tokens:
        return [_make_chunk('paragraph', heading, text)]
    sentences = split_sentences(text)
    if len(sentences) <= 1:
        return [_make_chunk('paragraph', heading, text)]
    acc: list[str] = []
    out: list[ChunkUnit] = []
    for sent in sentences:
        candidate = normalize_space(' '.join(acc + [sent]))
        if acc and token_estimate(candidate) > PROSE_TARGET:
            out.append(_make_chunk('paragraph', heading, ' '.join(acc)))
            acc = [sent]
        else:
            acc.append(sent)
    if acc:
        out.append(_make_chunk('paragraph', heading, ' '.join(acc)))
    return out


def _chunk_table(lines: list[str], heading: str | None) -> list[ChunkUnit]:
    rows = [ln.strip().strip('|') for ln in lines if ln.strip()]
    if len(rows) < 2:
        return [_make_chunk('table_block', heading, ' '.join(lines))]
    header = [c.strip() for c in rows[0].split('|')]
    data_rows = [r for r in rows[1:] if not re.match(r'^\s*[:-]+', r)]
    out: list[ChunkUnit] = []
    for row in data_rows:
        cells = [c.strip() for c in row.split('|')]
        parts = []
        for idx, cell in enumerate(cells):
            key = header[idx] if idx < len(header) else f'col_{idx+1}'
            parts.append(f'{key}: {cell}')
        row_text = '; '.join(parts)
        out.append(_make_chunk('table_row', heading, row_text))
    return out or [_make_chunk('table_block', heading, ' '.join(lines))]


def _make_chunk(chunk_type: str, heading: str | None, text: str) -> ChunkUnit:
    refs = sorted(set(PART_RE.findall(text)))
    protocols = []
    lowered = text.lower()
    if 'idnet' in lowered:
        protocols.append('IDNET')
    if 'mx' in lowered:
        protocols.append('MX')
    if 'idnac' in lowered:
        protocols.append('IDNAC')
    return ChunkUnit(chunk_type=chunk_type, heading=heading, text=normalize_space(text), token_estimate=token_estimate(text), part_number_refs=refs, protocol_tags=sorted(set(protocols)), metadata={})


def _is_heading(line: str) -> bool:
    if len(line) > 120:
        return False
    return bool(re.match(r'^(?:[A-Z0-9 .()\-_/]{4,}|\d+\.\d+|PART\s+\d+)', line.strip()))


def _looks_like_markdown_table_line(line: str) -> bool:
    return line.count('|') >= 2


def _looks_like_bullet(line: str) -> bool:
    return bool(re.match(r'^(?:[-*•]|\d+[\.)])\s+', line.strip()))
