from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class SourceDocument:
    id: str
    project_id: str
    doc_kind: str
    title: str
    source_path: str
    mime_type: Optional[str] = None
    sha256: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SourcePage:
    id: str
    document_id: str
    page_no: int
    image_path: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    ocr_text: str = ''
    markdown: str = ''
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ParagraphRecord:
    id: str
    project_id: str
    document_id: str
    page_id: str
    section_path: Optional[str]
    paragraph_ref: Optional[str]
    text: str
    source_kind: str
    sort_key: int
    raw_bbox: Optional[str] = None
    source_block_ids: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RequirementAtomRecord:
    id: str
    project_id: str
    paragraph_id: str
    ordinal: int
    text: str
    normalized_text: str
    axis_a: str
    axis_b: str
    axis_c: str
    axis_d: str
    obligation_strength: str = 'SHALL'
    subject_entity: Optional[str] = None
    attribute_name: Optional[str] = None
    operator: Optional[str] = None
    value_text: Optional[str] = None
    unit: Optional[str] = None
    standards_json: str = '[]'
    source_span_json: str = '{}'
    needs_visual: int = 0
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class KBChunk:
    id: str
    project_id: str
    document_id: str
    page_id: str
    chunk_type: str
    heading: Optional[str]
    text: str
    token_estimate: int
    part_number_refs: str = '[]'
    protocol_tags: str = '[]'
    bbox_json: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TextUnitRecord:
    id: str
    project_id: str
    document_id: str
    page_id: Optional[str]
    chunk_id: Optional[str]
    paragraph_id: Optional[str]
    unit_kind: str
    text: str
    token_estimate: int
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VisualAnchor:
    id: str
    project_id: str
    document_id: str
    page_id: str
    label: str
    anchor_type: str
    bbox_norm_json: str
    chunk_id: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VisualEvidenceRecord:
    id: str
    project_id: str
    document_id: str
    page_id: str
    chunk_id: Optional[str]
    label: str
    image_path: Optional[str]
    snippet_path: Optional[str]
    bbox_norm_json: Optional[str]
    text: str
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RetrievalIndexRecord:
    id: str
    project_id: str
    index_kind: str
    backend: str
    index_path: str
    item_count: int
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OfferTerm:
    id: str
    project_id: str
    term_type: str
    subject: str
    operator: str
    value_text: str
    unit: Optional[str] = None
    basis: Optional[str] = None
    source_document_id: Optional[str] = None
    page_id: Optional[str] = None
    paragraph_id: Optional[str] = None
    confidence: float = 0.8
    notes: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OfferConflict:
    id: str
    project_id: str
    subject: str
    description: str
    left_term_id: str
    right_term_id: str
    severity: str = 'HIGH'
    status: str = 'OPEN'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class QBOQItem:
    id: str
    project_id: str
    line_no: int
    part_number: str
    description: str
    qty: float
    uom: Optional[str] = None
    unit_price: Optional[float] = None
    total_price: Optional[float] = None
    protocol_family: Optional[str] = None
    panel_family: Optional[str] = None
    device_class: Optional[str] = None
    selected_role: Optional[str] = None
    host_panel_family: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProductFact:
    id: str
    project_id: str
    part_number: str
    fact_type: str
    fact_key: str
    fact_value: str
    unit: Optional[str] = None
    protocol_family: Optional[str] = None
    panel_family: Optional[str] = None
    product_family: Optional[str] = None
    confidence: float = 0.9
    trust_tier: str = 'PRIMARY'
    source_document_id: Optional[str] = None
    page_id: Optional[str] = None
    chunk_id: Optional[str] = None
    metadata_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GraphNode:
    id: str
    project_id: str
    node_type: str
    node_subtype: Optional[str]
    label: str
    canonical_key: str
    description: str
    attrs_json: str = '{}'
    source_priority: int = 100

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GraphEdge:
    id: str
    project_id: str
    edge_type: str
    src_node_id: str
    dst_node_id: str
    description: str
    weight: float = 1.0
    attrs_json: str = '{}'

    def dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerdictRecord:
    id: str
    run_id: str
    project_id: str
    paragraph_id: str
    atom_id: Optional[str]
    verdict: str
    statement: str
    confidence: float
    evidence_json: str = '[]'
    notes: Optional[str] = None

    def dict(self) -> dict[str, Any]:
        return asdict(self)
