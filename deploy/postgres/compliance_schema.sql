-- ============================================================
-- SIMPLEX SPEC COMPLIANCE ENGINE — MERGED PRODUCTION SCHEMA
-- ============================================================
-- Purpose: Paragraph-by-paragraph, atom-by-atom compliance adjudication
-- for Simplex Fire Alarm offers against consultant project specs.
--
-- Architecture: Three linked knowledge domains + verdict engine
--   Domain 1: Requirement (consultant spec side)
--   Domain 2: Product & Capability (Simplex solution side)
--   Domain 3: Evidence & Provenance (audit trail)
--   + Verdict engine, scope router, compliance output
--
-- Infrastructure: PostgreSQL 16 + pgvector + Neo4j (graph) + MinIO (objects)
-- Source: chatgptspecs.txt design + SimplexRAG schema + specscomply_v6 schema
-- ============================================================

-- Extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "vector";       -- pgvector for embeddings
CREATE EXTENSION IF NOT EXISTS "pg_trgm";      -- trigram for fuzzy text search

-- ============================================================
-- MULTI-TENANT CORE (from SimplexRAG)
-- ============================================================

CREATE TABLE IF NOT EXISTS organisations (
    organisation_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) UNIQUE NOT NULL,
    settings JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    user_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    email VARCHAR(255) UNIQUE NOT NULL,
    hashed_password TEXT NOT NULL,
    full_name VARCHAR(255),
    is_active BOOLEAN DEFAULT TRUE,
    role VARCHAR(50) DEFAULT 'viewer',   -- admin, engineer, viewer
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- PROJECT (central entity linking all domains)
-- ============================================================

CREATE TABLE IF NOT EXISTS projects (
    project_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    name VARCHAR(255) NOT NULL,
    description TEXT,
    -- Compliance-specific fields
    scope_of_work VARCHAR(80) NOT NULL DEFAULT 'SCOPE_1',
        -- SCOPE_1: Supply + supervision + programming + T&C (install by others)
        -- SCOPE_2: Supply + full installation + programming + T&C
        -- SCOPE_3: Supply + 2nd/3rd fix only (no 1st fix/conduit) + programming + T&C
    locked_panel_family VARCHAR(100),    -- 4100ES, 4010ES, 4007ES
    locked_protocol VARCHAR(50),         -- MX, IDNet, IDNAC
    jurisdiction_codes TEXT[] DEFAULT ARRAY['NFPA72','UL','EN54'],
    brand VARCHAR(100) DEFAULT 'simplex',
    brand_pack_version VARCHAR(50) DEFAULT 'v1',
    status VARCHAR(50) DEFAULT 'draft',  -- draft, ingesting, ready, evaluating, reviewed, archived
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- DOMAIN 3: EVIDENCE & PROVENANCE (source documents, pages, blocks)
-- This domain is foundational — all other domains reference it.
-- ============================================================

-- Source documents: PDFs (datasheets, specs, manuals, BOQs, drawings)
CREATE TABLE IF NOT EXISTS source_documents (
    document_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    -- Classification
    doc_kind VARCHAR(50) NOT NULL,
        -- datasheet, manual, spec, boq, drawing, offer, method_statement,
        -- cause_effect_matrix, listing_certificate, specgen_corpus
    title TEXT NOT NULL,
    filename TEXT,
    -- Storage (MinIO)
    storage_provider VARCHAR(20) DEFAULT 'minio',
    bucket VARCHAR(100) DEFAULT 'simplex-source-docs',
    object_key TEXT,                      -- MinIO path (relative)
    content_hash VARCHAR(64),             -- SHA-256 for dedup
    mime_type VARCHAR(100),
    file_size_bytes INTEGER,
    page_count INTEGER,
    -- Trust tier (from chatgptspecs.txt Section 5)
    trust_tier VARCHAR(20) NOT NULL DEFAULT 'PRIMARY',
        -- PRIMARY: official datasheets, manuals, listing certificates
        -- PROJECT: project BOM, offer, approved shop drawings
        -- SECONDARY: SpecGen corpus, historical compliance statements
    -- OCR metadata
    ocr_engine VARCHAR(50),              -- mistral, combo_deepseek_glm, manual
    ocr_model VARCHAR(100),
    -- Provenance
    source_path TEXT,                     -- original filesystem path (for traceability)
    revision VARCHAR(50),
    status VARCHAR(50) DEFAULT 'uploaded',
        -- uploaded, extracting, extracted, indexed, failed
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Pages within documents
CREATE TABLE IF NOT EXISTS document_pages (
    page_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    document_id UUID NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    page_no INTEGER NOT NULL,
    -- Storage
    image_key TEXT,                        -- MinIO key for page image
    ocr_markdown TEXT NOT NULL DEFAULT '',
    ocr_text_plain TEXT DEFAULT '',
    -- Dimensions
    width INTEGER,
    height INTEGER,
    dpi INTEGER DEFAULT 200,
    -- Quality
    ocr_confidence FLOAT,
    char_count INTEGER,
    -- Embeddings (pgvector)
    vision_embedding vector(768),         -- CLIP/ColPali per-page
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(document_id, page_no)
);

-- Atomic text blocks extracted from pages (layout-first chunking)
CREATE TABLE IF NOT EXISTS doc_blocks (
    block_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    project_id UUID REFERENCES projects(project_id),
    document_id UUID NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
    page_id UUID REFERENCES document_pages(page_id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    -- Block type (from chatgptspecs.txt Section 9)
    block_type VARCHAR(50) NOT NULL DEFAULT 'paragraph',
        -- heading, paragraph, bullet, table_row, table_group,
        -- figure_caption, footer, product_card, part_number_row
    text TEXT NOT NULL,
    text_plain TEXT,
    heading VARCHAR(500),
    -- Layout
    bbox JSONB,                           -- [x1, y1, x2, y2] normalized 0.0-1.0
    order_in_page INTEGER NOT NULL,
    -- Extracted references
    part_number_refs TEXT[] DEFAULT '{}',
    protocol_tags TEXT[] DEFAULT '{}',
    standard_refs TEXT[] DEFAULT '{}',
    -- Semantic sub-class (from chatgptspecs.txt Rule 4)
    semantic_class VARCHAR(50),
        -- overview, compatibility, approvals, environmental, wiring,
        -- mounting, programming, testing, ordering, limitations
    -- Quality
    confidence_score FLOAT DEFAULT 0.5,
    char_count INTEGER,
    token_estimate INTEGER,
    has_table BOOLEAN DEFAULT FALSE,
    has_part_number BOOLEAN DEFAULT FALSE,
    -- Embeddings
    text_embedding vector(1536),
    -- Trust and scope
    trust_tier VARCHAR(20) DEFAULT 'PRIMARY',
    scope_relevance_tags TEXT[] DEFAULT '{}',
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Block parent-child relationships
CREATE TABLE IF NOT EXISTS doc_block_edges (
    edge_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    parent_block_id UUID NOT NULL REFERENCES doc_blocks(block_id) ON DELETE CASCADE,
    child_block_id UUID NOT NULL REFERENCES doc_blocks(block_id) ON DELETE CASCADE,
    edge_type VARCHAR(50) NOT NULL,
    confidence FLOAT DEFAULT 1.0,
    UNIQUE(parent_block_id, child_block_id, edge_type)
);

-- Visual evidence regions (diagrams, tables, photos)
CREATE TABLE IF NOT EXISTS vision_regions (
    region_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    page_id UUID NOT NULL REFERENCES document_pages(page_id) ON DELETE CASCADE,
    document_id UUID NOT NULL REFERENCES source_documents(document_id),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    content_type VARCHAR(50) NOT NULL,
    bbox JSONB NOT NULL,
    caption TEXT,
    protocol_family VARCHAR(50),
    panel_family VARCHAR(100),
    device_type VARCHAR(100),
    vision_embedding vector(768),
    crop_image_key TEXT,                  -- MinIO key for cropped snippet
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- DOMAIN 2: PRODUCT & CAPABILITY (Simplex solution side)
-- From chatgptspecs.txt Section 6B and Section 7
-- ============================================================

-- Product facts extracted from datasheets (from specscomply_v6)
CREATE TABLE IF NOT EXISTS product_facts (
    fact_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    -- Part identification
    part_number VARCHAR(100) NOT NULL,
    product_family VARCHAR(100),
    device_class VARCHAR(100),
        -- panel, detector, base, module, mcp, notification, speaker,
        -- strobe, amplifier, power_supply, interface, accessory, cable
    -- Fact data (from chatgptspecs.txt mandatory PartNumber fields)
    fact_type VARCHAR(50) NOT NULL,
        -- PROTOCOL, COMPATIBILITY, CAPABILITY, FEATURE, STANDARD,
        -- NUMERIC, DESCRIPTIVE, RELATIONSHIP, ENVIRONMENTAL,
        -- ELECTRICAL, PHYSICAL, LIFECYCLE, REGION
    fact_key VARCHAR(100) NOT NULL,
    fact_value TEXT NOT NULL,
    unit VARCHAR(50),
    -- Context
    protocol_family VARCHAR(50),
    panel_family VARCHAR(100),
    -- Trust and confidence
    trust_tier VARCHAR(20) NOT NULL DEFAULT 'PRIMARY',
    confidence FLOAT NOT NULL DEFAULT 0.9,
    -- Evidence provenance (links to Domain 3)
    source_document_id UUID REFERENCES source_documents(document_id) ON DELETE SET NULL,
    page_id UUID REFERENCES document_pages(page_id) ON DELETE SET NULL,
    block_id UUID REFERENCES doc_blocks(block_id) ON DELETE SET NULL,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- DOMAIN 1: REQUIREMENT (consultant spec side)
-- From chatgptspecs.txt Section 2 (4-axis model) and Section 3
-- ============================================================

-- Spec sections (hierarchical)
CREATE TABLE IF NOT EXISTS spec_sections (
    section_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    document_id UUID NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
    -- Hierarchy
    parent_section_id UUID REFERENCES spec_sections(section_id) ON DELETE CASCADE,
    section_number VARCHAR(50),           -- "2.3.4"
    section_path TEXT[],                  -- {"Fire Detection", "Smoke Detectors"}
    title TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Spec paragraphs (raw text from consultant spec)
CREATE TABLE IF NOT EXISTS spec_paragraphs (
    paragraph_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    document_id UUID NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
    section_id UUID REFERENCES spec_sections(section_id) ON DELETE SET NULL,
    page_id UUID REFERENCES document_pages(page_id) ON DELETE SET NULL,
    -- Content
    paragraph_ref VARCHAR(50),            -- "2.15.A.4"
    text TEXT NOT NULL,
    sort_key INTEGER NOT NULL,
    -- Evidence location
    bbox JSONB,
    block_id UUID REFERENCES doc_blocks(block_id) ON DELETE SET NULL,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Clause atoms: the atomic unit of compliance judgment
-- From chatgptspecs.txt Section 2 (4-axis model) and Section 3
CREATE TABLE IF NOT EXISTS clause_atoms (
    atom_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    paragraph_id UUID NOT NULL REFERENCES spec_paragraphs(paragraph_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    -- Content
    text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    -- =========================================================
    -- FOUR-AXIS CLASSIFICATION (chatgptspecs.txt Section 2)
    -- =========================================================
    -- Axis A: Domain heading (22 categories)
    axis_a VARCHAR(80) NOT NULL DEFAULT 'UNCLASSIFIED',
        -- ADMINISTRATIVE_CONTRACTUAL, CODES_STANDARDS_AUTHORITY,
        -- SCOPE_RESPONSIBILITY, EXISTING_SYSTEM_CUTOVER,
        -- BASIS_OF_DESIGN, SYSTEM_ARCHITECTURE,
        -- PANELS_REPEATERS_ECC, NETWORK_PROTOCOL_INTEGRATION,
        -- DETECTION_DEVICES, MANUAL_INITIATION,
        -- NOTIFICATION_EVACUATION_VOICE, TELEPHONE_EMERGENCY_COMMS,
        -- INTERFACES_CONTROLS_CAUSE_EFFECT, POWER_BATTERY_ELECTRICAL,
        -- CABLING_CONTAINMENT_CONDUIT, INSTALLATION_MOUNTING_SPACING,
        -- PROGRAMMING_ZONING_SOFTWARE, TESTING_COMMISSIONING,
        -- DOCUMENTATION_SUBMITTALS_TRAINING, WARRANTY_MAINTENANCE_SLA,
        -- SPECIAL_HAZARD_SUPPRESSION, UNCLASSIFIED
    -- Axis B: Obligation type
    axis_b VARCHAR(50) NOT NULL DEFAULT 'comply',
        -- comply, provide, supply, install, supervise, coordinate,
        -- submit, test, witness, train, maintain, certify,
        -- allow_spare_capacity, monitor_control_interface
    -- Axis C: Responsibility owner
    axis_c VARCHAR(80) NOT NULL DEFAULT 'SIMPLEX_SUPPLY',
        -- SIMPLEX_SUPPLY, SIMPLEX_PROGRAMMING_TC, SIMPLEX_SUPERVISION,
        -- MEP_CONTRACTOR, OTHER_SPECIALIST, OWNER_OPERATOR,
        -- AHJ_AUTHORITY_DEPENDENT
    -- Axis D: Evidence class
    axis_d VARCHAR(80) NOT NULL DEFAULT 'DATASHEET',
        -- DATASHEET, CATALOG, LISTING_CERTIFICATE, PROJECT_BOM,
        -- SHOP_DRAWING, CAUSE_EFFECT_MATRIX, METHOD_STATEMENT,
        -- TEST_REPORT, MAINTENANCE_CONTRACT, SPECGEN_CORPUS,
        -- HUMAN_JUDGMENT_REQUIRED
    -- Obligation strength
    obligation_strength VARCHAR(20) NOT NULL DEFAULT 'SHALL',
        -- SHALL, MUST, SHOULD, MAY, WILL
    -- Extracted requirements
    subject_entity TEXT,                  -- "smoke detector", "MCP", "panel"
    attribute_name TEXT,                  -- "listing", "candela", "loop capacity"
    operator VARCHAR(20),                 -- ">=", "=", "includes", "complies_with"
    value_text TEXT,                      -- "UL 268", "75 cd", "1000 points"
    unit VARCHAR(50),
    -- Referenced standards
    standards_refs TEXT[] DEFAULT '{}',
    -- Scope routing result (computed by scope router)
    scope_verdict VARCHAR(30),
        -- IN_SCOPE, OUT_OF_SCOPE, PARTIAL_SCOPE
    scope_responsible_party VARCHAR(80),
    scope_note TEXT,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- OFFERED SOLUTION (from chatgptspecs.txt Section A.2)
-- ============================================================

-- BOQ / Bill of Quantities
CREATE TABLE IF NOT EXISTS boq_items (
    item_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    -- BOQ data
    line_no INTEGER NOT NULL,
    part_number VARCHAR(100) NOT NULL,
    description TEXT NOT NULL,
    qty REAL NOT NULL DEFAULT 0,
    uom VARCHAR(50),
    unit_price REAL,
    total_price REAL,
    -- Classification
    device_class VARCHAR(100),
    protocol_family VARCHAR(50),
    panel_family VARCHAR(100),
    selected_role VARCHAR(100),
    -- Evidence
    source_document_id UUID REFERENCES source_documents(document_id) ON DELETE SET NULL,
    matched_fact_ids UUID[] DEFAULT '{}',
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Offer terms: services, exclusions, deviations
CREATE TABLE IF NOT EXISTS offer_terms (
    term_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    term_type VARCHAR(50) NOT NULL,
        -- service_included, service_excluded, deviation,
        -- interface_offered, interface_excluded, special_condition
    subject TEXT NOT NULL,
    value_text TEXT NOT NULL,
    basis TEXT,
    confidence REAL NOT NULL DEFAULT 0.8,
    notes TEXT,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- VERDICT ENGINE (from chatgptspecs.txt Section F and Section 11)
-- ============================================================

-- Verdict runs: one run per compliance evaluation
CREATE TABLE IF NOT EXISTS verdict_runs (
    run_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    -- Run context
    scope_of_work VARCHAR(80) NOT NULL,
    evaluator VARCHAR(100) DEFAULT 'system',  -- system, user email
    status VARCHAR(50) DEFAULT 'running',
        -- running, completed, reviewed, approved
    -- Summary stats
    total_atoms INTEGER DEFAULT 0,
    comply_count INTEGER DEFAULT 0,
    partial_count INTEGER DEFAULT 0,
    not_comply_count INTEGER DEFAULT 0,
    by_others_count INTEGER DEFAULT 0,
    insufficient_count INTEGER DEFAULT 0,
    not_applicable_count INTEGER DEFAULT 0,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

-- Per-atom verdicts (from chatgptspecs.txt Section F)
CREATE TABLE IF NOT EXISTS verdict_records (
    verdict_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    run_id UUID NOT NULL REFERENCES verdict_runs(run_id) ON DELETE CASCADE,
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    -- What is being judged
    paragraph_id UUID NOT NULL REFERENCES spec_paragraphs(paragraph_id) ON DELETE CASCADE,
    atom_id UUID REFERENCES clause_atoms(atom_id) ON DELETE SET NULL,
    -- Verdict (from chatgptspecs.txt Section F)
    verdict VARCHAR(30) NOT NULL,
        -- COMPLY, PARTIAL_CONDITIONAL, NOT_COMPLY,
        -- BY_OTHERS_OUT_OF_SCOPE, NOT_APPLICABLE, INSUFFICIENT_EVIDENCE
    -- Compliance statement (consultant-style language)
    statement TEXT NOT NULL,
    -- Confidence and evidence
    confidence REAL NOT NULL DEFAULT 0.0,
    evidence JSONB NOT NULL DEFAULT '[]',
        -- [{source, trust_tier, fact_key, fact_value, document_id, page_no, block_id, text_excerpt}]
    -- Scope routing trace
    scope_decision JSONB DEFAULT '{}',
        -- {scope_of_work, responsible_party, note}
    -- Review
    reviewer_user_id UUID REFERENCES users(user_id),
    reviewer_verdict VARCHAR(30),         -- human override
    reviewer_note TEXT,
    review_status VARCHAR(30) DEFAULT 'pending',
        -- pending, approved, overridden, flagged
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- KB BUILD STATE (from specscomply_v6, adapted for PostgreSQL)
-- ============================================================

CREATE TABLE IF NOT EXISTS kb_build_runs (
    build_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    -- Build context
    corpus_root TEXT,
    build_type VARCHAR(50) DEFAULT 'full',   -- full, incremental, specgen_import
    status VARCHAR(50) DEFAULT 'running',
        -- running, completed, failed, cancelled
    -- Progress
    total_documents INTEGER DEFAULT 0,
    completed_documents INTEGER DEFAULT 0,
    failed_documents INTEGER DEFAULT 0,
    -- Results
    total_blocks INTEGER DEFAULT 0,
    total_facts INTEGER DEFAULT 0,
    total_pages INTEGER DEFAULT 0,
    -- Timing
    started_at TIMESTAMPTZ DEFAULT NOW(),
    heartbeat_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    elapsed_seconds REAL,
    -- Error log
    errors JSONB DEFAULT '[]',
    metadata JSONB DEFAULT '{}'
);

-- ============================================================
-- BRAND PACK VERSIONING (from SimplexRAG)
-- ============================================================

CREATE TABLE IF NOT EXISTS brand_packs (
    pack_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    brand VARCHAR(100) NOT NULL DEFAULT 'simplex',
    version VARCHAR(50) NOT NULL,
    neo4j_snapshot_key TEXT,
    faiss_text_index_key TEXT,
    faiss_visual_index_key TEXT,
    validator_rules JSONB DEFAULT '[]',
    dependencies JSONB DEFAULT '{}',
    test_suite_pass_rate FLOAT,
    changelog TEXT,
    is_active BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(brand, version)
);

-- ============================================================
-- EXPERIENCE MEMORY / LEARNING (from SimplexRAG)
-- ============================================================

CREATE TABLE IF NOT EXISTS experience_memory (
    experience_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID REFERENCES organisations(organisation_id),
    situation JSONB NOT NULL,
    intervention JSONB NOT NULL,
    result JSONB NOT NULL,
    surprise_score FLOAT DEFAULT 0.0,
    decay_factor FLOAT DEFAULT 1.0,
    situation_embedding vector(1536),
    tags TEXT[],
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- RETRIEVAL INDEXES (tracking FAISS/pgvector index builds)
-- ============================================================

CREATE TABLE IF NOT EXISTS retrieval_indexes (
    index_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    organisation_id UUID NOT NULL REFERENCES organisations(organisation_id),
    build_id UUID REFERENCES kb_build_runs(build_id),
    index_kind VARCHAR(50) NOT NULL,      -- faiss_text, faiss_visual, pgvector_text
    backend VARCHAR(50) NOT NULL,
    -- MinIO storage
    index_key TEXT,                        -- MinIO object key
    metadata_key TEXT,
    manifest_key TEXT,
    item_count INTEGER NOT NULL DEFAULT 0,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================================
-- INDEXES
-- ============================================================

-- Multi-tenant
CREATE INDEX IF NOT EXISTS idx_projects_org ON projects(organisation_id);
CREATE INDEX IF NOT EXISTS idx_source_docs_org ON source_documents(organisation_id);
CREATE INDEX IF NOT EXISTS idx_source_docs_project ON source_documents(project_id);
CREATE INDEX IF NOT EXISTS idx_source_docs_hash ON source_documents(content_hash);
CREATE INDEX IF NOT EXISTS idx_source_docs_kind ON source_documents(doc_kind);

-- Pages
CREATE INDEX IF NOT EXISTS idx_doc_pages_doc ON document_pages(document_id, page_no);

-- Blocks
CREATE INDEX IF NOT EXISTS idx_blocks_document ON doc_blocks(document_id);
CREATE INDEX IF NOT EXISTS idx_blocks_page ON doc_blocks(document_id, page_no);
CREATE INDEX IF NOT EXISTS idx_blocks_type ON doc_blocks(block_type);
CREATE INDEX IF NOT EXISTS idx_blocks_part ON doc_blocks USING gin(part_number_refs);

-- Full-text search
CREATE INDEX IF NOT EXISTS idx_blocks_text_trgm
    ON doc_blocks USING gin (text_plain gin_trgm_ops);

-- Product facts
CREATE INDEX IF NOT EXISTS idx_facts_part ON product_facts(part_number, fact_key);
CREATE INDEX IF NOT EXISTS idx_facts_org ON product_facts(organisation_id);
CREATE INDEX IF NOT EXISTS idx_facts_doc ON product_facts(source_document_id);

-- Spec structure
CREATE INDEX IF NOT EXISTS idx_sections_project ON spec_sections(project_id);
CREATE INDEX IF NOT EXISTS idx_paragraphs_project ON spec_paragraphs(project_id, sort_key);
CREATE INDEX IF NOT EXISTS idx_paragraphs_section ON spec_paragraphs(section_id);

-- Clause atoms (most queried table during evaluation)
CREATE INDEX IF NOT EXISTS idx_atoms_paragraph ON clause_atoms(paragraph_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_atoms_project ON clause_atoms(project_id);
CREATE INDEX IF NOT EXISTS idx_atoms_axis_a ON clause_atoms(axis_a);
CREATE INDEX IF NOT EXISTS idx_atoms_scope ON clause_atoms(scope_verdict);

-- BOQ
CREATE INDEX IF NOT EXISTS idx_boq_project ON boq_items(project_id, part_number);

-- Verdicts
CREATE INDEX IF NOT EXISTS idx_verdicts_run ON verdict_records(run_id);
CREATE INDEX IF NOT EXISTS idx_verdicts_verdict ON verdict_records(verdict);
CREATE INDEX IF NOT EXISTS idx_verdicts_review ON verdict_records(review_status);

-- Build runs
CREATE INDEX IF NOT EXISTS idx_builds_org ON kb_build_runs(organisation_id, status);

-- ============================================================
-- ROW-LEVEL SECURITY (multi-tenant isolation)
-- ============================================================

CREATE OR REPLACE FUNCTION get_current_org() RETURNS UUID AS $$
BEGIN
    RETURN current_setting('app.current_org', true)::UUID;
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
$$ LANGUAGE plpgsql STABLE;

ALTER TABLE projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE source_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE doc_blocks ENABLE ROW LEVEL SECURITY;
ALTER TABLE product_facts ENABLE ROW LEVEL SECURITY;
ALTER TABLE spec_paragraphs ENABLE ROW LEVEL SECURITY;
ALTER TABLE clause_atoms ENABLE ROW LEVEL SECURITY;
ALTER TABLE boq_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE verdict_records ENABLE ROW LEVEL SECURITY;

CREATE POLICY projects_org ON projects USING (organisation_id = get_current_org());
CREATE POLICY docs_org ON source_documents USING (organisation_id = get_current_org());
CREATE POLICY blocks_org ON doc_blocks USING (organisation_id = get_current_org());
CREATE POLICY facts_org ON product_facts USING (organisation_id = get_current_org());
CREATE POLICY paragraphs_org ON spec_paragraphs USING (organisation_id = get_current_org());
CREATE POLICY atoms_org ON clause_atoms USING (organisation_id = get_current_org());
CREATE POLICY boq_org ON boq_items USING (organisation_id = get_current_org());
CREATE POLICY verdicts_org ON verdict_records USING (organisation_id = get_current_org());

-- ============================================================
-- SEED DATA
-- ============================================================

INSERT INTO organisations (organisation_id, name, slug)
VALUES ('00000000-0000-0000-0000-000000000001', 'Development Org', 'dev')
ON CONFLICT (slug) DO NOTHING;

INSERT INTO users (user_id, organisation_id, email, hashed_password, full_name, role)
VALUES (
    '00000000-0000-0000-0000-000000000002',
    '00000000-0000-0000-0000-000000000001',
    'admin@simplex-compliance.local',
    '$2b$12$placeholder_hash_replace_in_production',
    'Admin User',
    'admin'
) ON CONFLICT (email) DO NOTHING;

INSERT INTO brand_packs (brand, version, changelog, is_active)
VALUES ('simplex', 'v1', 'Initial brand pack from Mistral OCR-3 datasheet extraction', TRUE)
ON CONFLICT (brand, version) DO NOTHING;

-- ============================================================
-- TABLE COMMENTS
-- ============================================================

COMMENT ON TABLE organisations IS 'Multi-tenant root: each customer/team is an organisation';
COMMENT ON TABLE projects IS 'Central entity: one project = one spec compliance evaluation';
COMMENT ON TABLE source_documents IS 'Domain 3: All ingested documents (datasheets, specs, BOQs, manuals)';
COMMENT ON TABLE document_pages IS 'Domain 3: Page-level OCR results with vision embeddings';
COMMENT ON TABLE doc_blocks IS 'Domain 3: Atomic text blocks with layout-first chunking';
COMMENT ON TABLE vision_regions IS 'Domain 3: Visual evidence regions for diagram/table verification';
COMMENT ON TABLE product_facts IS 'Domain 2: Extracted product facts (part → capability → evidence chain)';
COMMENT ON TABLE spec_sections IS 'Domain 1: Hierarchical spec section structure';
COMMENT ON TABLE spec_paragraphs IS 'Domain 1: Raw consultant spec paragraphs';
COMMENT ON TABLE clause_atoms IS 'Domain 1: Atomic requirement units with 4-axis classification';
COMMENT ON TABLE boq_items IS 'Offered solution: selected Simplex parts with quantities';
COMMENT ON TABLE offer_terms IS 'Offered solution: services, exclusions, deviations';
COMMENT ON TABLE verdict_runs IS 'Verdict engine: compliance evaluation runs';
COMMENT ON TABLE verdict_records IS 'Verdict engine: per-atom compliance verdicts with evidence';
COMMENT ON TABLE kb_build_runs IS 'KB pipeline: build state tracking for resumability';
COMMENT ON TABLE brand_packs IS 'Versioned brand knowledge snapshots (Neo4j + FAISS)';
COMMENT ON TABLE experience_memory IS 'Self-learning: situation → intervention → result memory';
