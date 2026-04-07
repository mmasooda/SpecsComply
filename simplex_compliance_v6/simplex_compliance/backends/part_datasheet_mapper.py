"""Map part numbers to their primary datasheets from the KB.

Uses part_number_refs in doc_blocks to find which documents contain data
about each part, then ranks documents to find the PRIMARY datasheet
(not installation manuals, programming guides, or service parts lists).

Scoring prioritizes:
  1. Block count — how many blocks in the document reference THIS part
  2. Document focus — fewer total parts = more focused datasheet
  3. Title patterns — S4098-0019 format indicates official Simplex datasheet
  4. Page count — typical datasheets are 2-8 pages
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

SHARED_KB_ORG = '00000000-0000-0000-0000-000000000001'

# Documents to EXCLUDE (not datasheets)
EXCLUDE_PATTERNS = [
    re.compile(r'install', re.I),
    re.compile(r'instruction', re.I),
    re.compile(r'programming\s*manual', re.I),
    re.compile(r'operator.s?\s*manual', re.I),
    re.compile(r'service\s*part\s*list', re.I),
    re.compile(r'trim\s*kit', re.I),
    re.compile(r'replacement', re.I),
    re.compile(r'NFPA', re.I),
    re.compile(r'wiring\s*guide', re.I),
    re.compile(r'handbook', re.I),
    re.compile(r'catalog', re.I),
    re.compile(r'brochure', re.I),
]

# Title patterns that indicate a Simplex product datasheet
# Note: many datasheet filenames have a numeric prefix like "1-S4098-0019", "3-S4099-0005"
DATASHEET_TITLE_BONUS = [
    (re.compile(r'S\d{4}-\d{4}', re.I), 8),        # "S4098-0019" or "1-S4098-0019" official format
    (re.compile(r'S49', re.I), 7),                   # "S49CMT-0001" or "5-S49xx" format
    (re.compile(r'^\d+-\d{4}-\d{4}', re.I), 6),     # "10-4090-0005" prefix-partnum format
    (re.compile(r'^\d{4}-\d{4}', re.I), 6),          # "4090-0011" pure part number
    (re.compile(r'datasheet', re.I), 6),
    (re.compile(r'data\s*sheet', re.I), 6),
    (re.compile(r'MX\d+', re.I), 5),                # "MX49060020" MX datasheet
    (re.compile(r'IDNet', re.I), 4),
    (re.compile(r'CONTROL\s*PANEL', re.I), 5),      # Panel datasheets
    (re.compile(r'ANNUNCIATOR', re.I), 5),           # Annunciator/repeater datasheets
]


def build_part_datasheet_map(pg_db, org_id: str) -> dict[str, dict]:
    """Build a complete part-number → primary-datasheet mapping.

    Searches both the project's org AND the shared KB org.
    Scores each candidate datasheet and picks the best one per part.
    """
    # Query all part→document associations with block counts AND total unique parts per doc
    rows = pg_db.query("""
        SELECT
            unnest AS part_number,
            sd.document_id,
            sd.title,
            sd.object_key,
            sd.bucket,
            sd.page_count,
            COUNT(*) AS block_count,
            doc_parts.total_parts
        FROM doc_blocks db
        CROSS JOIN LATERAL unnest(db.part_number_refs) AS unnest
        JOIN source_documents sd ON sd.document_id = db.document_id
        LEFT JOIN (
            SELECT db2.document_id, COUNT(DISTINCT unnest2) AS total_parts
            FROM doc_blocks db2
            CROSS JOIN LATERAL unnest(db2.part_number_refs) AS unnest2
            WHERE db2.part_number_refs IS NOT NULL AND db2.part_number_refs != '{}'
            GROUP BY db2.document_id
        ) doc_parts ON doc_parts.document_id = sd.document_id
        WHERE db.part_number_refs IS NOT NULL
        AND db.part_number_refs != '{}'
        AND sd.organisation_id IN (%s, %s)
        AND sd.doc_kind = 'datasheet'
        AND sd.object_key IS NOT NULL
        GROUP BY unnest, sd.document_id, sd.title, sd.object_key, sd.bucket,
                 sd.page_count, doc_parts.total_parts
        ORDER BY unnest, block_count DESC
    """, (org_id, SHARED_KB_ORG))

    # Score each document for each part
    part_candidates = {}  # part -> [(score, doc_info)]
    for row in rows:
        pn = row['part_number']
        title = row['title'] or ''
        page_count = row.get('page_count') or 0
        block_count = row['block_count']
        total_parts = row.get('total_parts') or 1

        # Skip excluded documents
        if any(p.search(title) for p in EXCLUDE_PATTERNS):
            continue

        # Skip oversized documents (installation manuals, sample submittals, handbooks)
        # Allow up to 30 pages — some legitimate datasheets (FFT phone, panel) are 20-28 pages
        max_pages = 30
        if page_count > max_pages:
            continue

        # --- SCORING ---
        score = 0

        # 1. Block count — THE most important signal. More blocks = more relevant
        #    A datasheet that mentions this part in 5 blocks is much better than one with 1
        score += block_count * 4  # 5 blocks = +20, 1 block = +4

        # 2. Document focus — fewer total parts = more focused datasheet
        #    A 6-page doc covering 5 parts is better than one covering 50+ parts
        #    But 20-30 parts is normal for product family datasheets (e.g., TrueAlarm Sensors)
        if total_parts <= 5:
            score += 10
        elif total_parts <= 15:
            score += 5
        elif total_parts <= 30:
            score += 2
        elif total_parts <= 50:
            score -= 2  # Mild penalty for generic docs
        else:
            score -= 8  # Strong penalty for catalogs/handbooks

        # 3. Page count — typical datasheets are 2-8 pages
        if 2 <= page_count <= 8:
            score += 5
        elif page_count == 1:
            score += 2  # Single page might be too brief
        elif page_count > 10:
            score -= 3  # Larger docs are less likely to be focused datasheets

        # 4. Title pattern bonus
        for pattern, bonus in DATASHEET_TITLE_BONUS:
            if pattern.search(title):
                score += bonus
                break

        # 5. Part number in title — strong signal for dedicated datasheet
        if pn in title:
            score += 12

        # 6. Part prefix in title — weaker but still useful
        pn_prefix = pn.split('-')[0] if '-' in pn else pn[:4]
        if pn_prefix in title and pn not in title:
            score += 3

        if pn not in part_candidates:
            part_candidates[pn] = []
        part_candidates[pn].append((score, {
            'document_id': str(row['document_id']),
            'title': title,
            'object_key': row['object_key'],
            'bucket': row.get('bucket', 'simplex-source-docs'),
            'block_count': block_count,
            'total_parts': total_parts,
            'page_count': page_count,
            'score': score,
        }))

    # Select best datasheet for each part
    result = {}
    for pn, candidates in part_candidates.items():
        candidates.sort(key=lambda x: x[0], reverse=True)
        best_score, best_doc = candidates[0]
        result[pn] = best_doc

    logger.info('Built part→datasheet map: %d parts mapped to datasheets', len(result))
    return result


def store_part_datasheet_map(pg_db, org_id: str, mapping: dict[str, dict]) -> int:
    """Store the part→datasheet mapping as product_facts for persistence."""
    count = 0
    import uuid
    for pn, doc in mapping.items():
        existing = pg_db.query_one(
            "SELECT fact_id FROM product_facts WHERE part_number = %s AND fact_key = 'primary_datasheet' AND organisation_id = %s",
            (pn, org_id),
        )
        if existing:
            pg_db.execute(
                "UPDATE product_facts SET fact_value = %s, metadata = %s::jsonb WHERE fact_id = %s",
                (doc['title'], '{"document_id":"' + doc['document_id'] + '","object_key":"' + (doc['object_key'] or '') + '","score":' + str(doc['score']) + '}',
                 existing['fact_id']),
            )
        else:
            pg_db.execute(
                "INSERT INTO product_facts (fact_id, organisation_id, part_number, fact_type, fact_key, fact_value, "
                "source_document_id, trust_tier, confidence, metadata) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                (str(uuid.uuid4()), org_id, pn, 'REFERENCE', 'primary_datasheet', doc['title'],
                 doc['document_id'], 'PRIMARY', min(1.0, doc['score'] / 30.0),
                 '{"object_key":"' + (doc['object_key'] or '') + '","block_count":' + str(doc['block_count']) + '}'),
            )
        count += 1
    logger.info('Stored %d part→datasheet mappings in product_facts', count)
    return count
