from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from .chunking import chunk_markdown
from .db import Database
from .glm_ocr import ingest_glm_ocr_output
from .models import KBChunk, ProductFact, TextUnitRecord, VisualAnchor, VisualEvidenceRecord
from .util import new_id, json_dumps, json_loads, normalize_space, uniq

PART_RE = re.compile(r'\b(?:\d{4}-\d{4}|\d{4}ES|[A-Z0-9]{2,8}ES)\b')
STANDARD_RE = re.compile(r'\b(?:UL\s?\d+[A-Z-]*|EN\s?\d+[A-Z-]*|BS\s?EN\s?\d+[A-Z-]*|NFPA\s?\d+[A-Z-]*)\b', re.I)
PANEL_RE = re.compile(r'\b(4100ES|4010ES|4007ES)\b', re.I)
SENTENCE_SPLIT_RE = re.compile(r'(?<=[\.;:!?])\s+')


def ingest_kb_from_glm_ocr(db: Database, project_id: str, ocr_path: str | Path, title: str | None = None, doc_kind: str = 'datasheet', ocr_client=None, mistral_client=None) -> dict[str, int]:
    # Wrap entire document ingest in one transaction so partial ingests roll back cleanly
    with db.transaction():
        document_id = ingest_glm_ocr_output(db, project_id, ocr_path, title=title, doc_kind=doc_kind, ocr_client=ocr_client, mistral_client=mistral_client)
        chunk_count = build_chunks_for_document(db, project_id, document_id, doc_kind)
        fact_count = extract_product_facts_for_document(db, project_id, document_id)
    return {'document_id': document_id, 'chunks': chunk_count, 'facts': fact_count}


def build_chunks_for_document(db: Database, project_id: str, document_id: str, doc_kind: str) -> int:
    pages = db.query('SELECT * FROM source_pages WHERE document_id = ? ORDER BY page_no', (document_id,))
    count = 0
    with db.transaction():
        for page in pages:
            chunks = chunk_markdown(page['markdown'] or page['ocr_text'], doc_kind)
            block_bboxes = _collect_page_bboxes(db, document_id, page['id'])
            for chunk in chunks:
                bbox = _guess_bbox(chunk.text, block_bboxes)
                record = KBChunk(
                    id=new_id('chunk'),
                    project_id=project_id,
                    document_id=document_id,
                    page_id=page['id'],
                    chunk_type=chunk.chunk_type,
                    heading=chunk.heading,
                    text=chunk.text,
                    token_estimate=chunk.token_estimate,
                    part_number_refs=json_dumps(chunk.part_number_refs),
                    protocol_tags=json_dumps(chunk.protocol_tags),
                    bbox_json=json_dumps(bbox) if bbox else None,
                    metadata_json=json_dumps({'doc_kind': doc_kind}),
                )
                db.insert_record('kb_chunks', record)
                db.insert_record(
                    'text_units',
                    TextUnitRecord(
                        id=new_id('tu'),
                        project_id=project_id,
                        document_id=document_id,
                        page_id=page['id'],
                        chunk_id=record.id,
                        paragraph_id=None,
                        unit_kind='kb_chunk',
                        text=chunk.text,
                        token_estimate=chunk.token_estimate,
                        metadata_json=json_dumps({'doc_kind': doc_kind, 'chunk_type': chunk.chunk_type, 'heading': chunk.heading}),
                    ),
                )
                db.insert_record(
                    'visual_evidence',
                    VisualEvidenceRecord(
                        id=new_id('ve'),
                        project_id=project_id,
                        document_id=document_id,
                        page_id=page['id'],
                        chunk_id=record.id,
                        label=chunk.heading or chunk.chunk_type,
                        image_path=page['image_path'],
                        snippet_path=None,
                        bbox_norm_json=json_dumps(bbox) if bbox else None,
                        text=chunk.text,
                        metadata_json=json_dumps({'doc_kind': doc_kind, 'chunk_type': chunk.chunk_type}),
                    ),
                )
                count += 1
                if bbox:
                    anchor = VisualAnchor(id=new_id('anchor'), project_id=project_id, document_id=document_id, page_id=page['id'], label=chunk.heading or chunk.chunk_type, anchor_type='AUTO_CHUNK', bbox_norm_json=json_dumps(bbox), chunk_id=record.id)
                    db.insert_record('visual_anchors', anchor)
    return count


def extract_product_facts_for_document(db: Database, project_id: str, document_id: str) -> int:
    chunks = db.query('SELECT * FROM kb_chunks WHERE document_id = ? ORDER BY page_id, id', (document_id,))
    count = 0
    page_context_parts = {}
    for row in chunks:
        text = row['text']
        part_refs = json_loads(row['part_number_refs'], []) or PART_RE.findall(text)
        if part_refs:
            existing = page_context_parts.get(row['page_id'], [])
            page_context_parts[row['page_id']] = uniq(existing + part_refs)
        elif any(k in text.lower() for k in ['this panel', 'panel option', 'control panel', 'main fire alarm control panel', 'panel']):
            part_refs = page_context_parts.get(row['page_id'], [])[:1]
        if not part_refs:
            continue
        chunk_count = extract_facts_from_text(db, project_id, document_id, row['page_id'], row['id'], text, part_refs)
        count += chunk_count
    return count


def extract_facts_from_text(db: Database, project_id: str, document_id: str, page_id: str, chunk_id: str, text: str, part_refs: list[str]) -> int:
    facts = []
    lowered = text.lower()
    standards = uniq([s.upper() for s in STANDARD_RE.findall(text)])
    for part in part_refs:
        for std in standards:
            facts.append(_fact(project_id, part, 'STANDARD', 'standard', std, document_id, page_id, chunk_id))
        if 'mx' in lowered:
            facts.append(_fact(project_id, part, 'PROTOCOL', 'protocol_family', 'MX', document_id, page_id, chunk_id, protocol_family='MX'))
        if 'idnet' in lowered:
            facts.append(_fact(project_id, part, 'PROTOCOL', 'protocol_family', 'IDNET', document_id, page_id, chunk_id, protocol_family='IDNET'))
        if 'idnac' in lowered:
            facts.append(_fact(project_id, part, 'PROTOCOL', 'protocol_family', 'IDNAC', document_id, page_id, chunk_id, protocol_family='IDNAC'))
        if 'built in isolator' in lowered or 'built-in isolator' in lowered or 'integral isolator' in lowered:
            facts.append(_fact(project_id, part, 'CAPABILITY', 'built_in_isolator', 'true', document_id, page_id, chunk_id))
        if 'isolator base' in lowered:
            facts.append(_fact(project_id, part, 'CAPABILITY', 'isolator_base', 'true', document_id, page_id, chunk_id))
        if 'fire fighters telephone' in lowered or 'firefighter' in lowered and 'telephone' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'firefighters_telephone', 'true', document_id, page_id, chunk_id))
        if 'bacnet' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'bacnet', 'true', document_id, page_id, chunk_id))
        if 'graphics annunciator' in lowered or 'graphic annunciator' in lowered or 'workstation' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'graphics_workstation', 'true', document_id, page_id, chunk_id))
        if 'printer' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'printer', 'true', document_id, page_id, chunk_id))
        if 'voice evacuation' in lowered or 'speaker' in lowered and 'evacuation' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'voice_evacuation', 'true', document_id, page_id, chunk_id))
        if 'paging microphone' in lowered or ('paging' in lowered and 'microphone' in lowered):
            if any(k in lowered for k in ['no paging', 'not included', 'without paging', 'no paging and no']):
                facts.append(_fact(project_id, part, 'FEATURE', 'paging_microphone', 'false', document_id, page_id, chunk_id))
            else:
                facts.append(_fact(project_id, part, 'FEATURE', 'paging_microphone', 'true', document_id, page_id, chunk_id))
        if 'remote alarm indicator' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'remote_indicator', 'true', document_id, page_id, chunk_id))
        if 'double action' in lowered:
            facts.append(_fact(project_id, part, 'FEATURE', 'double_action', 'true', document_id, page_id, chunk_id))
        description = _extract_part_description(text, part)
        if description:
            facts.append(_fact(project_id, part, 'DESCRIPTIVE', 'description', description, document_id, page_id, chunk_id))
        compatible_panels = _extract_compatible_panels(text)
        for panel in compatible_panels:
            facts.append(_fact(project_id, part, 'COMPATIBILITY', 'compatible_panel', panel, document_id, page_id, chunk_id, panel_family=panel))
        hosted_on = _extract_host_panels(text)
        for panel in hosted_on:
            facts.append(_fact(project_id, part, 'COMPATIBILITY', 'host_panel', panel, document_id, page_id, chunk_id, panel_family=panel))
        for key, val, unit in _extract_numeric_facts(text):
            facts.append(_fact(project_id, part, 'NUMERIC', key, val, document_id, page_id, chunk_id, unit=unit))
    facts.extend(_extract_relationship_facts(project_id, document_id, page_id, chunk_id, text, part_refs))
    dedup = []
    seen = set()
    for fact in facts:
        key = (fact.part_number, fact.fact_key, fact.fact_value, fact.unit)
        if key not in seen:
            seen.add(key)
            dedup.append(fact)
    with db.transaction():
        for fact in dedup:
            db.insert_record('product_facts', fact)
    return len(dedup)


def import_topological_anchors(db: Database, project_id: str, document_id: str, anchor_path: str | Path) -> int:
    import json
    data = json.loads(Path(anchor_path).read_text(encoding='utf-8'))
    anchors = data.get('foveation_zones') or data.get('anchors') or []
    page_id = data.get('page_id')
    if not page_id:
        row = db.query_one('SELECT id FROM source_pages WHERE document_id = ? ORDER BY page_no LIMIT 1', (document_id,))
        page_id = row['id'] if row else None
    if not page_id:
        return 0
    count = 0
    with db.transaction():
        for item in anchors:
            bbox = item.get('bbox') or item.get('bbox_norm')
            if not bbox:
                continue
            anchor = VisualAnchor(id=new_id('anchor'), project_id=project_id, document_id=document_id, page_id=page_id, label=item.get('label') or item.get('feature') or 'anchor', anchor_type=item.get('topology') or item.get('anchor_type') or 'MANUAL', bbox_norm_json=json_dumps(bbox), metadata_json=json_dumps({'hints': item.get('lang2act_hints') or [], 'semantic_validation': data.get('semantic_validation', {})}))
            db.insert_record('visual_anchors', anchor)
            count += 1
    return count


def _fact(project_id: str, part: str, fact_type: str, fact_key: str, fact_value: str, document_id: str, page_id: str, chunk_id: str, unit: str | None = None, protocol_family: str | None = None, panel_family: str | None = None):
    return ProductFact(id=new_id('fact'), project_id=project_id, part_number=part, fact_type=fact_type, fact_key=fact_key, fact_value=str(fact_value), unit=unit, protocol_family=protocol_family, panel_family=panel_family, source_document_id=document_id, page_id=page_id, chunk_id=chunk_id)


def _extract_compatible_panels(text: str) -> list[str]:
    lowered = text.lower()
    out = []
    if 'compatible with' in lowered:
        out.extend([m.upper() for m in PANEL_RE.findall(text)])
    return uniq(out)


def _extract_host_panels(text: str) -> list[str]:
    m = re.findall(r'\bfor\s+(4100ES|4010ES|4007ES)\b', text, re.I)
    return uniq([x.upper() for x in m])


def _extract_numeric_facts(text: str):
    out = []
    patterns = [
        (r'up to\s+(\d{2,5})\s+points', 'max_addressable_points', 'points'),
        (r'no more than\s+(\d{1,4})\s+addressable devices', 'max_devices_per_loop', 'devices'),
        (r'(\d{1,3})\s*hours?\s+in\s+quiescent', 'standby_hours', 'hours'),
        (r'(\d{1,3})\s*(?:minutes?|mins?)\s+(?:continuously\s+)?in\s+the\s+event\s+of\s+mains\s+failure', 'alarm_minutes', 'minutes'),
        (r'minimum\s+(\d{1,3})\s*dBA', 'sound_level_min', 'dBA'),
        (r'up to\s+(\d{1,4})\s+W', 'speaker_power_watts', 'W'),
    ]
    for pattern, key, unit in patterns:
        for match in re.findall(pattern, text, re.I):
            out.append((key, match, unit))
    return out


def _extract_part_description(text: str, part: str) -> str | None:
    match = re.search(rf'{re.escape(part)}[:\s,-]+([^\n\.]{{12,220}})', text, re.I)
    if match:
        return normalize_space(match.group(1))[:220]
    lowered = text.lower()
    if part in text:
        if 'detector' in lowered or 'sensor' in lowered:
            return normalize_space(text)[:220]
        if any(k in lowered for k in ['module', 'card', 'panel', 'base', 'annunciator']):
            return normalize_space(text)[:220]
    return None


def _extract_relationship_facts(project_id: str, document_id: str, page_id: str, chunk_id: str, text: str, part_refs: list[str]):
    facts = []
    for sentence in SENTENCE_SPLIT_RE.split(normalize_space(text)):
        refs = uniq(PART_RE.findall(sentence))
        if len(refs) < 2:
            continue
        role_map = {ref: _infer_part_role(sentence, ref) for ref in refs}
        bases = [ref for ref, role in role_map.items() if role == 'base']
        detectors = [ref for ref, role in role_map.items() if role == 'detector']
        modules = [ref for ref, role in role_map.items() if role == 'module']
        panels = [ref for ref, role in role_map.items() if role == 'panel']

        for detector in detectors:
            for base in bases:
                facts.append(_fact(project_id, detector, 'RELATIONSHIP', 'requires_base', base, document_id, page_id, chunk_id))
                facts.append(_fact(project_id, base, 'RELATIONSHIP', 'compatible_detector', detector, document_id, page_id, chunk_id))
        for module in modules:
            for panel in panels:
                facts.append(_fact(project_id, module, 'RELATIONSHIP', 'host_panel', panel, document_id, page_id, chunk_id, panel_family=panel))
        if 'compatible with' in sentence.lower() or 'use with' in sentence.lower():
            for ref in refs:
                for other in refs:
                    if ref != other:
                        facts.append(_fact(project_id, ref, 'RELATIONSHIP', 'compatible_accessory', other, document_id, page_id, chunk_id))
    return facts


def _infer_part_role(sentence: str, part: str) -> str:
    window = sentence.lower()
    idx = window.find(part.lower())
    if idx >= 0:
        before = window[max(0, idx - 24):idx]
        after = window[idx + len(part): idx + len(part) + 24]
        local = f'{before} {after}'
        if 'detector' in before or 'sensor' in before:
            return 'detector'
        if 'base' in before or 'base' in after:
            return 'base'
        if 'module' in before or 'card' in before or 'interface' in before:
            return 'module'
        if 'panel' in before or part.upper() in {'4100ES', '4010ES', '4007ES'}:
            return 'panel'
        window = window[max(0, idx - 50): idx + len(part) + 50]
    if 'detector' in window or 'sensor' in window:
        return 'detector'
    if 'base' in window:
        return 'base'
    if 'module' in window or 'card' in window or 'interface' in window:
        return 'module'
    if 'panel' in window or part.upper() in {'4100ES', '4010ES', '4007ES'}:
        return 'panel'
    return 'part'


def _collect_page_bboxes(db: Database, document_id: str, page_id: str):
    rows = db.query('SELECT text, raw_bbox FROM paragraphs WHERE document_id = ? AND page_id = ?', (document_id, page_id))
    items = []
    for row in rows:
        bbox = json_loads(row['raw_bbox'], None)
        if bbox:
            items.append((row['text'], bbox))
    return items


def _guess_bbox(chunk_text: str, block_bboxes):
    lowered = chunk_text.lower()
    for text, bbox in block_bboxes:
        short = normalize_space(text).lower()
        if short and (short in lowered or lowered[:120] in short):
            return bbox
    return None
