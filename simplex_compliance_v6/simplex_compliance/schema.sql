PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    scope_mode TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_documents (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    doc_kind TEXT NOT NULL,
    title TEXT NOT NULL,
    source_path TEXT NOT NULL,
    mime_type TEXT,
    sha256 TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_pages (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    image_path TEXT,
    width INTEGER,
    height INTEGER,
    ocr_text TEXT NOT NULL DEFAULT '',
    markdown TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS paragraphs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES source_pages(id) ON DELETE CASCADE,
    section_path TEXT,
    paragraph_ref TEXT,
    text TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    sort_key INTEGER NOT NULL,
    raw_bbox TEXT,
    source_block_ids TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS requirement_atoms (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    paragraph_id TEXT NOT NULL REFERENCES paragraphs(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    axis_a TEXT NOT NULL,
    axis_b TEXT NOT NULL,
    axis_c TEXT NOT NULL,
    axis_d TEXT NOT NULL,
    obligation_strength TEXT NOT NULL DEFAULT 'SHALL',
    subject_entity TEXT,
    attribute_name TEXT,
    operator TEXT,
    value_text TEXT,
    unit TEXT,
    standards_json TEXT NOT NULL DEFAULT '[]',
    source_span_json TEXT NOT NULL DEFAULT '{}',
    needs_visual INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS kb_chunks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES source_pages(id) ON DELETE CASCADE,
    chunk_type TEXT NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    token_estimate INTEGER NOT NULL,
    part_number_refs TEXT NOT NULL DEFAULT '[]',
    protocol_tags TEXT NOT NULL DEFAULT '[]',
    bbox_json TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS text_units (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
    page_id TEXT REFERENCES source_pages(id) ON DELETE SET NULL,
    chunk_id TEXT REFERENCES kb_chunks(id) ON DELETE SET NULL,
    paragraph_id TEXT REFERENCES paragraphs(id) ON DELETE SET NULL,
    unit_kind TEXT NOT NULL,
    text TEXT NOT NULL,
    token_estimate INTEGER NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS visual_anchors (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES source_pages(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    anchor_type TEXT NOT NULL,
    bbox_norm_json TEXT NOT NULL,
    chunk_id TEXT REFERENCES kb_chunks(id) ON DELETE SET NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS visual_evidence (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES source_documents(id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES source_pages(id) ON DELETE CASCADE,
    chunk_id TEXT REFERENCES kb_chunks(id) ON DELETE SET NULL,
    label TEXT NOT NULL,
    image_path TEXT,
    snippet_path TEXT,
    bbox_norm_json TEXT,
    text TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS retrieval_indexes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    index_kind TEXT NOT NULL,
    backend TEXT NOT NULL,
    index_path TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS offer_terms (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    term_type TEXT NOT NULL,
    subject TEXT NOT NULL,
    operator TEXT NOT NULL,
    value_text TEXT NOT NULL,
    unit TEXT,
    basis TEXT,
    source_document_id TEXT REFERENCES source_documents(id) ON DELETE SET NULL,
    page_id TEXT REFERENCES source_pages(id) ON DELETE SET NULL,
    paragraph_id TEXT REFERENCES paragraphs(id) ON DELETE SET NULL,
    confidence REAL NOT NULL DEFAULT 0.8,
    notes TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS offer_conflicts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    left_term_id TEXT NOT NULL REFERENCES offer_terms(id) ON DELETE CASCADE,
    right_term_id TEXT NOT NULL REFERENCES offer_terms(id) ON DELETE CASCADE,
    severity TEXT NOT NULL DEFAULT 'HIGH',
    status TEXT NOT NULL DEFAULT 'OPEN'
);

CREATE TABLE IF NOT EXISTS qboq_items (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL,
    part_number TEXT NOT NULL,
    description TEXT NOT NULL,
    qty REAL NOT NULL,
    uom TEXT,
    unit_price REAL,
    total_price REAL,
    protocol_family TEXT,
    panel_family TEXT,
    device_class TEXT,
    selected_role TEXT,
    host_panel_family TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS product_facts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    part_number TEXT NOT NULL,
    fact_type TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    unit TEXT,
    protocol_family TEXT,
    panel_family TEXT,
    product_family TEXT,
    confidence REAL NOT NULL DEFAULT 0.9,
    trust_tier TEXT NOT NULL DEFAULT 'PRIMARY',
    source_document_id TEXT REFERENCES source_documents(id) ON DELETE SET NULL,
    page_id TEXT REFERENCES source_pages(id) ON DELETE SET NULL,
    chunk_id TEXT REFERENCES kb_chunks(id) ON DELETE SET NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS graph_nodes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    node_type TEXT NOT NULL,
    node_subtype TEXT,
    label TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    description TEXT NOT NULL,
    attrs_json TEXT NOT NULL DEFAULT '{}',
    source_priority INTEGER NOT NULL DEFAULT 100,
    UNIQUE(project_id, canonical_key)
);

CREATE TABLE IF NOT EXISTS graph_edges (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    edge_type TEXT NOT NULL,
    src_node_id TEXT NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    dst_node_id TEXT NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    attrs_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS verdict_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS verdict_records (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES verdict_runs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    paragraph_id TEXT NOT NULL REFERENCES paragraphs(id) ON DELETE CASCADE,
    atom_id TEXT REFERENCES requirement_atoms(id) ON DELETE SET NULL,
    verdict TEXT NOT NULL,
    statement TEXT NOT NULL,
    confidence REAL NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_source_pages_document ON source_pages(document_id, page_no);
CREATE INDEX IF NOT EXISTS idx_paragraphs_project ON paragraphs(project_id, sort_key);
CREATE INDEX IF NOT EXISTS idx_atoms_paragraph ON requirement_atoms(paragraph_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON kb_chunks(document_id, page_id);
CREATE INDEX IF NOT EXISTS idx_text_units_project ON text_units(project_id, document_id, unit_kind);
CREATE INDEX IF NOT EXISTS idx_offer_terms_project ON offer_terms(project_id, subject);
CREATE INDEX IF NOT EXISTS idx_qboq_project ON qboq_items(project_id, part_number);
CREATE INDEX IF NOT EXISTS idx_product_facts_part ON product_facts(project_id, part_number, fact_key);
CREATE INDEX IF NOT EXISTS idx_graph_edges_src ON graph_edges(project_id, src_node_id);
CREATE INDEX IF NOT EXISTS idx_visual_evidence_project ON visual_evidence(project_id, document_id, page_id);
