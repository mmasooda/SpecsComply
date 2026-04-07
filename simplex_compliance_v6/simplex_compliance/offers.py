from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterable

from .db import Database
from .models import OfferConflict, OfferTerm
from .util import new_id, json_dumps


SUBJECT_KEYWORDS = {
    'installation': ['installation', 'installations', 'fixing'],
    'programming': ['programming'],
    'testing_commissioning': ['testing', 'commissioning'],
    'wiring': ['wiring', 'cabling', 'cables'],
    'conduiting': ['conduit', 'conduiting', 'trunking', 'tray'],
    'maintenance': ['maintenance'],
    'warranty': ['warranty'],
    'supervision': ['supervision'],
    'training': ['training', 'instruction'],
    'spares': ['spares', 'spare parts'],
    'labor': ['labour', 'labor'],
}


TERM_PATTERNS = [
    ('scope_include', re.compile(r'\b(?:scope|price)\s+includes?\b', re.I), 'INCLUDE'),
    ('scope_exclude', re.compile(r'\bexcluded?\b', re.I), 'EXCLUDE'),
    ('warranty_clause', re.compile(r'\bwarranty\b', re.I), 'DECLARE'),
    ('maintenance_clause', re.compile(r'\bmaintenance\b', re.I), 'DECLARE'),
]


def extract_offer_terms(db: Database, project_id: str) -> list[str]:
    paragraphs = db.query(
        """
        SELECT p.*, pg.page_no FROM paragraphs p
        JOIN source_documents d ON d.id = p.document_id
        JOIN source_pages pg ON pg.id = p.page_id
        WHERE p.project_id = ? AND d.doc_kind IN ('offer', 'quotation', 'qboq_offer')
        ORDER BY p.sort_key
        """,
        (project_id,),
    )
    created: list[str] = []
    for row in paragraphs:
        text = row['text']
        lowered = text.lower()
        term_type, operator = _classify_term(text, row['section_path'])
        if not term_type:
            continue
        subjects = _extract_subjects(text)
        if term_type == 'warranty_clause':
            for subject, value, unit, basis in _extract_warranty_terms(text):
                record = OfferTerm(id=new_id('offer'), project_id=project_id, term_type='warranty_period', subject=subject, operator='DECLARE', value_text=value, unit=unit, basis=basis, source_document_id=row['document_id'], page_id=row['page_id'], paragraph_id=row['id'], notes=text)
                db.insert_record('offer_terms', record)
                created.append(record.id)
            if 'separate contract' in lowered and 'maintenance' in lowered:
                record = OfferTerm(id=new_id('offer'), project_id=project_id, term_type='maintenance', subject='maintenance', operator='SEPARATE_CONTRACT', value_text='separate contract', source_document_id=row['document_id'], page_id=row['page_id'], paragraph_id=row['id'], notes=text)
                db.insert_record('offer_terms', record)
                created.append(record.id)
            continue
        if term_type == 'maintenance_clause' and 'separate contract' in lowered:
            record = OfferTerm(id=new_id('offer'), project_id=project_id, term_type='maintenance', subject='maintenance', operator='SEPARATE_CONTRACT', value_text='separate contract', source_document_id=row['document_id'], page_id=row['page_id'], paragraph_id=row['id'], notes=text)
            db.insert_record('offer_terms', record)
            created.append(record.id)
        if not subjects:
            subjects = ['general_scope']
        for subject in subjects:
            record = OfferTerm(id=new_id('offer'), project_id=project_id, term_type=term_type, subject=subject, operator=operator, value_text='true', source_document_id=row['document_id'], page_id=row['page_id'], paragraph_id=row['id'], notes=text)
            db.insert_record('offer_terms', record)
            created.append(record.id)
        for rt, val in _extract_service_sla(text):
            record = OfferTerm(id=new_id('offer'), project_id=project_id, term_type=rt, subject=rt, operator='DECLARE', value_text=val[0], unit=val[1], source_document_id=row['document_id'], page_id=row['page_id'], paragraph_id=row['id'], notes=text)
            db.insert_record('offer_terms', record)
            created.append(record.id)
    created.extend(_detect_offer_conflicts(db, project_id))
    return created


def _classify_term(text: str, section_path: str | None = None):
    section = (section_path or '').lower()
    if 'exclusion' in section:
        return 'scope_exclude', 'EXCLUDE'
    if 'scope' in section:
        return 'scope_include', 'INCLUDE'
    if 'warranty' in section:
        return 'warranty_clause', 'DECLARE'
    if 'maintenance' in section:
        return 'maintenance_clause', 'DECLARE'
    for term_type, pattern, operator in TERM_PATTERNS:
        if pattern.search(text):
            return term_type, operator
    return None, None


def _extract_subjects(text: str) -> list[str]:
    lowered = text.lower()
    subjects = [name for name, keys in SUBJECT_KEYWORDS.items() if any(k in lowered for k in keys)]
    return subjects


def _extract_warranty_terms(text: str):
    lowered = text.lower()
    basis = None
    if 'from date of delivery' in lowered or 'from delivery' in lowered:
        basis = 'DELIVERY'
    elif 'substantial completion' in lowered or 'taking over' in lowered or 'taking-over' in lowered:
        basis = 'TAKING_OVER'
    matches = re.findall(r'(\d+)\s*(months?|years?)', text, re.I)
    out = []
    for num, unit in matches:
        out.append(('warranty', num, unit.lower(), basis))
    return out


def _extract_service_sla(text: str):
    out = []
    rt = re.search(r'response time[^\d]*(\d+)\s*(hours?|minutes?)', text, re.I)
    if rt:
        out.append(('response_time', (rt.group(1), rt.group(2).lower())))
    mttr = re.search(r'\bMTTR\b[^\d]*(\d+)\s*(hours?|minutes?)', text, re.I)
    if mttr:
        out.append(('mttr', (mttr.group(1), mttr.group(2).lower())))
    return out


def _detect_offer_conflicts(db: Database, project_id: str) -> list[str]:
    rows = db.query('SELECT * FROM offer_terms WHERE project_id = ? ORDER BY subject', (project_id,))
    by_subject: dict[str, list] = defaultdict(list)
    for row in rows:
        by_subject[row['subject']].append(row)
    created: list[str] = []
    for subject, terms in by_subject.items():
        includes = [t for t in terms if t['operator'] == 'INCLUDE']
        excludes = [t for t in terms if t['operator'] == 'EXCLUDE']
        if includes and excludes:
            conflict = OfferConflict(id=new_id('conflict'), project_id=project_id, subject=subject, description=f'Subject "{subject}" is both included and excluded in the offer.', left_term_id=includes[0]['id'], right_term_id=excludes[0]['id'])
            db.insert_record('offer_conflicts', conflict)
            created.append(conflict.id)
    return created
