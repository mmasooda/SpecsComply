"""Production KB build pipeline using PostgreSQL + Neo4j + MinIO + Mistral OCR.

This is the production version of kb_pipeline.py that:
  - Uses PostgreSQL instead of SQLite
  - Stores artifacts in MinIO
  - Builds Neo4j graphs
  - Uses Mistral OCR-3 as primary OCR engine
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)


def sanitize_text(text: str | None) -> str:
    """Remove invalid UTF-8 sequences and control characters before PostgreSQL INSERT.

    PostgreSQL strictly rejects invalid byte sequences. Mistral OCR sometimes produces
    truncated multibyte characters (0xe2 0x80...) or overlong encodings (0xc0 0x2d).
    """
    if not text:
        return ''
    # Encode to UTF-8 with errors='replace' to catch bad sequences, then decode back
    clean = text.encode('utf-8', errors='replace').decode('utf-8', errors='replace')
    # Strip NUL bytes and C0 control characters (except newline/tab)
    clean = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', clean)
    return clean


# Simplex part number pattern — comprehensive to capture all manufacturer formats
# Matches: 4098-5265, 4100ES, 6010-300, VEP, EL3RSPK, 49WPBB-AVVOWR, 4190, LQ 350, etc.
PART_RE = re.compile(
    r'\b(?:'
    r'\d{4}-\d{3,4}'               # Standard: 4098-5265, 6010-300
    r'|\d{3,4}ES'                  # Panel families: 4100ES, 4010ES
    r'|[A-Z0-9]{2,8}ES'           # Generic ES suffix
    r'|VEP|EL3RSPK|49WPBB-AVVOWR' # Known non-standard parts
    r'|[A-Z]{2,}\d+[A-Z]*'        # Alphanumeric: EL3RSPK, FMM1
    r'|[A-Z]+\d*-[A-Z0-9]+'       # Hyphenated alpha: VESDA-E, FMM-1
    r')\b'
)
# Noise words to exclude from part number matches in datasheet text
_KB_PART_NOISE = frozenset({
    'UL', 'EN', 'BS', 'NFPA', 'FM', 'ULC', 'CSA', 'CE', 'IP', 'AC', 'DC',
    'LED', 'LCD', 'USB', 'CPU', 'RAM', 'SSD', 'HDD',
    'WP', 'VA', 'HZ', 'DB', 'MM', 'CM', 'KG', 'LB',
    'THE', 'AND', 'FOR', 'WITH', 'FROM', 'THIS', 'THAT', 'ALL', 'NOT',
    'REV', 'PAGE', 'DATE', 'NOTE', 'ITEM', 'TYPE',
})
STANDARD_RE = re.compile(r'\b(?:UL\s?\d+[A-Z-]*|EN\s?\d+[A-Z-]*|BS\s?EN\s?\d+[A-Z-]*|NFPA\s?\d+[A-Z-]*)\b', re.I)
PANEL_RE = re.compile(r'\b(4100ES|4010ES|4007ES)\b', re.I)


def build_kb_production(
    pg_db,
    neo4j_graph,
    object_store,
    mistral_api_key: str,
    corpus_root: str | Path,
    org_id: str = '00000000-0000-0000-0000-000000000001',
    pdf_limit: int | None = None,
    continue_on_error: bool = True,
) -> dict:
    """Run the full production KB build pipeline.

    1. Scan corpus for PDFs
    2. OCR each via Mistral OCR-3
    3. Extract blocks, facts into PostgreSQL
    4. Upload artifacts to MinIO
    5. Build Neo4j product + evidence graphs
    """
    run_id = str(uuid.uuid4())
    run_start = time.time()
    corpus_root = Path(corpus_root)

    # Create build run record
    pg_db.execute(
        'INSERT INTO kb_build_runs (build_id, organisation_id, corpus_root, status) VALUES (%s, %s, %s, %s)',
        (run_id, org_id, str(corpus_root), 'running'),
    )

    # Scan for PDFs
    pdfs = sorted(corpus_root.rglob('*.pdf'))
    if pdf_limit:
        pdfs = pdfs[:pdf_limit]

    pg_db.execute(
        'UPDATE kb_build_runs SET total_documents = %s WHERE build_id = %s',
        (len(pdfs), run_id),
    )

    logger.info('KB build %s starting: %d PDFs from %s', run_id[:8], len(pdfs), corpus_root)

    completed = 0
    failed = 0
    total_blocks = 0
    total_facts = 0
    total_pages = 0
    errors = []

    for idx, pdf in enumerate(pdfs):
        doc_start = time.time()
        logger.info('[%d/%d] Processing: %s', idx + 1, len(pdfs), pdf.name)

        try:
            result = _ingest_one_pdf(pg_db, object_store, mistral_api_key, pdf, org_id)
            completed += 1
            total_blocks += result['blocks']
            total_facts += result['facts']
            total_pages += result['pages']
            elapsed = time.time() - doc_start
            logger.info('[%d/%d] OK: %s (%.1fs, %d pages, %d blocks, %d facts)',
                        idx + 1, len(pdfs), pdf.name, elapsed,
                        result['pages'], result['blocks'], result['facts'])
        except Exception as exc:
            failed += 1
            elapsed = time.time() - doc_start
            logger.warning('[%d/%d] FAILED: %s (%.1fs) — %s', idx + 1, len(pdfs), pdf.name, elapsed, exc)
            errors.append({'file': pdf.name, 'error': str(exc)})
            # CRITICAL: PostgreSQL requires explicit rollback after a failed statement.
            # Without this, all subsequent commands fail with "InFailedSqlTransaction".
            try:
                pg_db.conn.rollback()
            except Exception:
                pass
            if not continue_on_error:
                raise

        # Update build progress
        pg_db.execute(
            'UPDATE kb_build_runs SET completed_documents = %s, failed_documents = %s, '
            'total_blocks = %s, total_facts = %s, total_pages = %s, '
            'heartbeat_at = NOW(), errors = %s::jsonb WHERE build_id = %s',
            (completed, failed, total_blocks, total_facts, total_pages,
             json.dumps(errors), run_id),
        )

    # Build Neo4j graphs
    logger.info('Building Neo4j product graph...')
    facts = pg_db.query(
        'SELECT * FROM product_facts WHERE organisation_id = %s',
        (org_id,),
    )
    product_stats = neo4j_graph.build_product_graph_from_facts(
        [dict(f) for f in facts], org_id
    )
    logger.info('Product graph: %d nodes, %d edges', product_stats['nodes'], product_stats['edges'])

    logger.info('Building Neo4j evidence graph...')
    docs = pg_db.query('SELECT document_id, title, doc_kind, trust_tier FROM source_documents WHERE organisation_id = %s', (org_id,))
    pages = pg_db.query(
        'SELECT dp.page_id, dp.page_no, dp.document_id FROM document_pages dp '
        'JOIN source_documents sd ON sd.document_id = dp.document_id '
        'WHERE sd.organisation_id = %s', (org_id,),
    )
    blocks = pg_db.query(
        'SELECT block_id, block_type, page_id, has_part_number, LEFT(text, 500) as text '
        'FROM doc_blocks WHERE organisation_id = %s', (org_id,),
    )
    evidence_stats = neo4j_graph.build_evidence_graph_from_docs(
        [dict(d) for d in docs],
        [dict(p) for p in pages],
        [dict(b) for b in blocks],
    )
    logger.info('Evidence graph: %d nodes, %d edges', evidence_stats['nodes'], evidence_stats['edges'])

    # Finalize build run
    elapsed_total = time.time() - run_start
    pg_db.execute(
        'UPDATE kb_build_runs SET status = %s, completed_documents = %s, failed_documents = %s, '
        'total_blocks = %s, total_facts = %s, total_pages = %s, '
        'completed_at = NOW(), elapsed_seconds = %s, errors = %s::jsonb WHERE build_id = %s',
        ('completed', completed, failed, total_blocks, total_facts, total_pages,
         elapsed_total, json.dumps(errors), run_id),
    )

    neo4j_stats = neo4j_graph.get_stats()

    manifest = {
        'build_id': run_id,
        'status': 'completed',
        'elapsed_seconds': round(elapsed_total, 1),
        'documents_completed': completed,
        'documents_failed': failed,
        'total_pages': total_pages,
        'total_blocks': total_blocks,
        'total_facts': total_facts,
        'neo4j_nodes': neo4j_stats['nodes'],
        'neo4j_edges': neo4j_stats['edges'],
        'product_graph': product_stats,
        'evidence_graph': evidence_stats,
        'errors': errors,
    }

    logger.info('KB build %s complete: %d docs in %.0fs, %d blocks, %d facts, Neo4j: %d nodes / %d edges',
                run_id[:8], completed, elapsed_total, total_blocks, total_facts,
                neo4j_stats['nodes'], neo4j_stats['edges'])

    return manifest


def _ingest_one_pdf(pg_db, object_store, mistral_api_key: str, pdf_path: Path, org_id: str) -> dict:
    """Ingest one PDF: Mistral OCR → PostgreSQL blocks + facts → MinIO artifacts."""
    from ..util import sha256_file

    content_hash = sha256_file(pdf_path)
    doc_id = str(uuid.uuid4())

    # Check if already ingested (dedup by hash)
    existing = pg_db.query_one(
        'SELECT document_id FROM source_documents WHERE content_hash = %s AND organisation_id = %s',
        (content_hash, org_id),
    )
    if existing:
        logger.info('  Skipping (already ingested): %s', pdf_path.name)
        # Return counts for existing doc
        blocks = pg_db.query_one('SELECT COUNT(*) AS c FROM doc_blocks WHERE document_id = %s', (existing['document_id'],))
        facts = pg_db.query_one('SELECT COUNT(*) AS c FROM product_facts WHERE source_document_id = %s', (existing['document_id'],))
        pages = pg_db.query_one('SELECT COUNT(*) AS c FROM document_pages WHERE document_id = %s', (existing['document_id'],))
        return {'document_id': existing['document_id'], 'blocks': blocks['c'], 'facts': facts['c'], 'pages': pages['c']}

    # Upload PDF to MinIO
    minio_key = f'datasheets/{pdf_path.name}'
    object_store.put_file('simplex-source-docs', minio_key, pdf_path)

    # OCR via Mistral
    ocr_result = _mistral_ocr(mistral_api_key, pdf_path)
    ocr_pages = ocr_result.get('pages', [])

    # Cache OCR result in MinIO
    ocr_json = json.dumps(ocr_result, ensure_ascii=False)
    ocr_key = f'ocr/{pdf_path.stem}.mistral.json'
    object_store.put_bytes('simplex-ocr-cache', ocr_key, ocr_json.encode('utf-8'), 'application/json')

    # Insert source document
    pg_db.execute(
        'INSERT INTO source_documents (document_id, organisation_id, doc_kind, title, filename, '
        'storage_provider, bucket, object_key, content_hash, mime_type, page_count, '
        'trust_tier, ocr_engine, ocr_model, source_path, status) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
        (doc_id, org_id, 'datasheet', pdf_path.stem, pdf_path.name,
         'minio', 'simplex-source-docs', minio_key, content_hash, 'application/pdf',
         len(ocr_pages), 'PRIMARY', 'mistral', ocr_result.get('model', 'mistral-ocr-latest'),
         str(pdf_path), 'extracted'),
    )

    # Insert pages and blocks
    block_count = 0
    for page_data in ocr_pages:
        page_no = page_data.get('index', 0) + 1
        markdown = sanitize_text(page_data.get('markdown', ''))
        dims = page_data.get('dimensions', {})
        page_id = str(uuid.uuid4())

        pg_db.execute(
            'INSERT INTO document_pages (page_id, document_id, organisation_id, page_no, '
            'ocr_markdown, ocr_text_plain, width, height, char_count) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (page_id, doc_id, org_id, page_no, markdown, markdown,
             dims.get('width'), dims.get('height'), len(markdown)),
        )

        # Split markdown into blocks
        blocks = _split_markdown_to_blocks(markdown, page_no)
        for order_idx, block in enumerate(blocks):
            block_id = str(uuid.uuid4())
            part_refs = [p for p in PART_RE.findall(block['text']) if p.upper() not in _KB_PART_NOISE and len(p) >= 2]
            std_refs = [s.upper() for s in STANDARD_RE.findall(block['text'])]

            pg_db.execute(
                'INSERT INTO doc_blocks (block_id, organisation_id, document_id, page_id, page_no, '
                'block_type, text, text_plain, heading, order_in_page, '
                'part_number_refs, standard_refs, char_count, token_estimate, '
                'has_table, has_part_number) '
                'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                (block_id, org_id, doc_id, page_id, page_no,
                 block['block_type'], block['text'], block['text'], block.get('heading'),
                 order_idx, part_refs, std_refs, len(block['text']),
                 max(1, len(block['text'].split()) // 1),
                 '|' in block['text'], bool(part_refs)),
            )
            block_count += 1

    # Extract product facts
    fact_count = _extract_facts_pg(pg_db, doc_id, org_id)

    return {'document_id': doc_id, 'blocks': block_count, 'facts': fact_count, 'pages': len(ocr_pages)}


def _mistral_ocr(api_key: str, pdf_path: Path) -> dict:
    """Call Mistral OCR-3 API. Returns raw JSON response."""
    b64 = base64.standard_b64encode(pdf_path.read_bytes()).decode('ascii')
    payload = {
        'model': 'mistral-ocr-latest',
        'document': {
            'type': 'document_url',
            'document_url': f'data:application/pdf;base64,{b64}',
        },
        'include_image_base64': False,
    }
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        'https://api.mistral.ai/v1/ocr',
        data=body,
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _split_markdown_to_blocks(markdown: str, page_no: int) -> list[dict]:
    """Split markdown into atomic blocks (layout-first chunking)."""
    blocks = []
    current_heading = None
    buffer = []

    for line in markdown.split('\n'):
        stripped = line.strip()
        if not stripped:
            if buffer:
                text = '\n'.join(buffer).strip()
                if text:
                    blocks.append({
                        'block_type': _classify_block(text),
                        'text': text,
                        'heading': current_heading,
                    })
                buffer = []
            continue

        if stripped.startswith('#'):
            # Flush buffer
            if buffer:
                text = '\n'.join(buffer).strip()
                if text:
                    blocks.append({
                        'block_type': _classify_block(text),
                        'text': text,
                        'heading': current_heading,
                    })
                buffer = []
            current_heading = stripped.lstrip('#').strip()
            blocks.append({
                'block_type': 'heading',
                'text': current_heading,
                'heading': current_heading,
            })
        elif '|' in stripped and stripped.startswith('|'):
            # Table row — accumulate
            buffer.append(line)
        else:
            buffer.append(line)

    # Flush final buffer
    if buffer:
        text = '\n'.join(buffer).strip()
        if text:
            blocks.append({
                'block_type': _classify_block(text),
                'text': text,
                'heading': current_heading,
            })

    return blocks


def _classify_block(text: str) -> str:
    """Classify a text block by type."""
    if '|' in text and text.strip().startswith('|'):
        return 'table_row'
    if text.strip().startswith(('-', '*', '•')):
        return 'bullet'
    if re.match(r'^\d+[.)]\s', text.strip()):
        return 'numbered'
    if len(text) < 120 and text.strip().isupper():
        return 'heading'
    return 'paragraph'


def _extract_facts_pg(pg_db, document_id: str, org_id: str) -> int:
    """Extract product facts from doc_blocks and insert into product_facts."""
    blocks = pg_db.query(
        'SELECT block_id, text, page_id, part_number_refs FROM doc_blocks '
        'WHERE document_id = %s ORDER BY page_no, order_in_page',
        (document_id,),
    )
    count = 0
    seen = set()

    for block in blocks:
        text = block['text']
        part_refs = block['part_number_refs'] or []
        if not part_refs:
            part_refs = PART_RE.findall(text)
        # Filter out noise words that match the expanded regex
        part_refs = [p for p in part_refs if p.upper() not in _KB_PART_NOISE and len(p) >= 2]
        if not part_refs:
            continue

        lowered = text.lower()

        for part in part_refs:
            facts_to_insert = []

            # Protocol detection
            if 'mx' in lowered:
                facts_to_insert.append(('PROTOCOL', 'protocol_family', 'MX', None, 'MX', None))
            if 'idnet' in lowered:
                facts_to_insert.append(('PROTOCOL', 'protocol_family', 'IDNET', None, 'IDNET', None))

            # Standard detection
            for std in STANDARD_RE.findall(text):
                facts_to_insert.append(('STANDARD', 'standard', std.upper(), None, None, None))

            # Panel compatibility
            for panel in PANEL_RE.findall(text):
                if 'compatible' in lowered or 'for' in lowered:
                    facts_to_insert.append(('COMPATIBILITY', 'compatible_panel', panel.upper(), None, None, panel.upper()))

            # Feature detection
            if 'built-in isolator' in lowered or 'built in isolator' in lowered:
                facts_to_insert.append(('CAPABILITY', 'built_in_isolator', 'true', None, None, None))
            if 'bacnet' in lowered:
                facts_to_insert.append(('FEATURE', 'bacnet', 'true', None, None, None))
            if 'voice evacuation' in lowered or ('speaker' in lowered and 'evacuation' in lowered):
                facts_to_insert.append(('FEATURE', 'voice_evacuation', 'true', None, None, None))

            for fact_type, fact_key, fact_value, unit, protocol, panel in facts_to_insert:
                dedup_key = (part, fact_key, fact_value)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                fact_id = str(uuid.uuid4())
                pg_db.execute(
                    'INSERT INTO product_facts (fact_id, organisation_id, part_number, '
                    'fact_type, fact_key, fact_value, unit, protocol_family, panel_family, '
                    'trust_tier, source_document_id, page_id, block_id) '
                    'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (fact_id, org_id, part, fact_type, fact_key, fact_value,
                     unit, protocol, panel, 'PRIMARY', document_id,
                     block['page_id'], block['block_id']),
                )
                count += 1

    return count
