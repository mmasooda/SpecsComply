from __future__ import annotations

import csv
import json
from pathlib import Path

from .chunking import chunk_markdown
from .db import Database
from .models import KBChunk, SourceDocument, SourcePage, TextUnitRecord, VisualEvidenceRecord
from .util import new_id, json_dumps, sha256_file


CURATED_SPECGEN_FILES = (
    'comprehensive_analysis.json',
    'deep_dive_complete_analysis.json',
    'README.md',
    'USER_GUIDE.md',
    'WIZARD_USER_GUIDE.md',
    'ORIGINAL_SYSTEM_LOGIC_ANALYSIS.md',
)


def import_specgen_corpus(db: Database, project_id: str, repo_path: str | Path, curated_only: bool = True) -> list[str]:
    root = Path(repo_path)
    imported: list[str] = []
    for path in _iter_specgen_paths(root, curated_only=curated_only):
        imported.extend(_import_one(db, project_id, path))
    return imported


def _iter_specgen_paths(root: Path, curated_only: bool = True) -> list[Path]:
    if curated_only:
        return [root / name for name in CURATED_SPECGEN_FILES if (root / name).exists()]
    out = []
    for path in root.rglob('*'):
        if path.is_dir() or path.suffix.lower() not in {'.json', '.csv', '.md', '.markdown', '.txt'}:
            continue
        out.append(path)
    return sorted(out)


def _import_one(db: Database, project_id: str, path: Path) -> list[str]:
    if path.name in {'comprehensive_analysis.json', 'deep_dive_complete_analysis.json'}:
        return _import_specgen_analysis_json(db, project_id, path)
    texts: list[str] = []
    if path.suffix.lower() == '.json':
        data = json.loads(path.read_text(encoding='utf-8'))
        texts.extend(_extract_texts(data))
    elif path.suffix.lower() == '.csv':
        with path.open('r', encoding='utf-8', newline='') as f:
            for row in csv.DictReader(f):
                for key in ['paragraph', 'text', 'content', 'description']:
                    if row.get(key):
                        texts.append(str(row[key]))
                        break
    else:
        raw = path.read_text(encoding='utf-8')
        texts.extend([p.strip() for p in raw.split('\n\n') if p.strip()])
    if not texts:
        return []
    with db.transaction():
        doc = SourceDocument(id=new_id('doc'), project_id=project_id, doc_kind='specgen_corpus', title=path.name, source_path=str(path), sha256=sha256_file(path), metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen', 'import_mode': 'curated'}))
        db.insert_record('source_documents', doc)
        page = SourcePage(id=new_id('page'), document_id=doc.id, page_no=1, ocr_text='\n\n'.join(texts), markdown='\n\n'.join(texts))
        db.insert_record('source_pages', page)
        chunk_ids: list[str] = []
        for text in texts:
            for chunk in chunk_markdown(text, 'specgen'):
                record = KBChunk(id=new_id('chunk'), project_id=project_id, document_id=doc.id, page_id=page.id, chunk_type=chunk.chunk_type, heading=chunk.heading, text=chunk.text, token_estimate=chunk.token_estimate, part_number_refs=json_dumps(chunk.part_number_refs), protocol_tags=json_dumps(chunk.protocol_tags), metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen'}))
                db.insert_record('kb_chunks', record)
                db.insert_record('text_units', TextUnitRecord(id=new_id('tu'), project_id=project_id, document_id=doc.id, page_id=page.id, chunk_id=record.id, paragraph_id=None, unit_kind='specgen_chunk', text=chunk.text, token_estimate=chunk.token_estimate, metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen'})))
                db.insert_record('visual_evidence', VisualEvidenceRecord(id=new_id('ve'), project_id=project_id, document_id=doc.id, page_id=page.id, chunk_id=record.id, label=chunk.heading or chunk.chunk_type, image_path=None, snippet_path=None, bbox_norm_json=None, text=chunk.text, metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen'})))
                chunk_ids.append(record.id)
    return chunk_ids


def _extract_texts(data):
    if isinstance(data, str):
        return [data]
    if isinstance(data, list):
        out = []
        for item in data:
            out.extend(_extract_texts(item))
        return out
    if isinstance(data, dict):
        out = []
        for k, v in data.items():
            if k.lower() in {'paragraph', 'text', 'content', 'description'} and isinstance(v, str):
                out.append(v)
            else:
                out.extend(_extract_texts(v))
        return out
    return []


def _import_specgen_analysis_json(db: Database, project_id: str, path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding='utf-8'))
    templates = data.get('templates') or data.get('templates_analysis') or {}
    if not isinstance(templates, dict):
        return []

    imported: list[str] = []
    for template_name, template in templates.items():
        paragraphs = template.get('paragraphs') or []
        texts = []
        for idx, para in enumerate(paragraphs, start=1):
            text = _extract_specgen_paragraph_text(para)
            if len(text) < 20:
                continue
            style = para.get('style') or ''
            level = para.get('level') or ''
            prefix = f'{template_name} P{idx:04d}'
            enriched = f'{prefix}\nStyle: {style}\nLevel: {level}\n{text}'.strip()
            texts.append(enriched)
        if not texts:
            continue
        with db.transaction():
            doc = SourceDocument(id=new_id('doc'), project_id=project_id, doc_kind='specgen_corpus', title=f'{path.name}:{template_name}', source_path=str(path), sha256=sha256_file(path), metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen_analysis', 'template': template_name, 'import_mode': 'curated'}))
            db.insert_record('source_documents', doc)
            page = SourcePage(id=new_id('page'), document_id=doc.id, page_no=1, ocr_text='\n\n'.join(texts), markdown='\n\n'.join(texts), metadata_json=json_dumps({'template': template_name}))
            db.insert_record('source_pages', page)
            for text in texts:
                for chunk in chunk_markdown(text, 'specgen'):
                    record = KBChunk(id=new_id('chunk'), project_id=project_id, document_id=doc.id, page_id=page.id, chunk_type=chunk.chunk_type, heading=chunk.heading, text=chunk.text, token_estimate=chunk.token_estimate, part_number_refs=json_dumps(chunk.part_number_refs), protocol_tags=json_dumps(chunk.protocol_tags), metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen_analysis', 'template': template_name}))
                    db.insert_record('kb_chunks', record)
                    db.insert_record('text_units', TextUnitRecord(id=new_id('tu'), project_id=project_id, document_id=doc.id, page_id=page.id, chunk_id=record.id, paragraph_id=None, unit_kind='specgen_chunk', text=chunk.text, token_estimate=chunk.token_estimate, metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen_analysis', 'template': template_name})))
                    db.insert_record('visual_evidence', VisualEvidenceRecord(id=new_id('ve'), project_id=project_id, document_id=doc.id, page_id=page.id, chunk_id=record.id, label=chunk.heading or chunk.chunk_type, image_path=None, snippet_path=None, bbox_norm_json=None, text=chunk.text, metadata_json=json_dumps({'trust_tier': 'SECONDARY', 'source': 'specgen_analysis', 'template': template_name})))
                    imported.append(record.id)
    return imported


def _extract_specgen_paragraph_text(para: dict) -> str:
    direct = (para.get('content') or para.get('text') or '').strip()
    if direct:
        return direct
    pieces = []
    for child in para.get('children') or []:
        tag = (child.get('tag') or '').lower()
        text = (child.get('text') or '').strip()
        if not text:
            continue
        if tag in {'text', 'help'}:
            pieces.append(text)
    return '\n'.join(pieces).strip()
