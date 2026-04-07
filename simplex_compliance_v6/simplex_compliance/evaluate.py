from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from .compatibility import validate_project_compatibility
from .db import Database
from .models import VerdictRecord
from .power_budget import compute_power_and_capacity
from .scope import route_installation_atom
from .util import json_dumps, json_loads, new_id

VERDICTS = {
    'COMPLY', 'COMPLY_WITH_NOTE', 'NOT_COMPLY', 'BY_OTHERS', 'NEEDS_CLARIFICATION', 'NOT_APPLICABLE', 'INSUFFICIENT_EVIDENCE'
}


def evaluate_project(db: Database, project_id: str, output_dir: str | Path | None = None) -> dict:
    run_id = new_id('run')
    db.insert_record('verdict_runs', {'id': run_id, 'project_id': project_id, 'metadata_json': '{}'})
    project = db.query_one('SELECT * FROM projects WHERE id = ?', (project_id,))
    scope_mode = project['scope_mode'] if project else None
    offer_terms = db.query('SELECT * FROM offer_terms WHERE project_id = ?', (project_id,))
    offer_map = _build_offer_map(offer_terms)
    compatibility_violations = validate_project_compatibility(db, project_id, _derive_spec_requirements(db, project_id))
    power_report = compute_power_and_capacity(db, project_id)
    offer_conflicts = [dict(r) for r in db.query('SELECT * FROM offer_conflicts WHERE project_id = ?', (project_id,))]
    paragraphs = db.query('SELECT * FROM paragraphs WHERE project_id = ? AND source_kind = ? ORDER BY sort_key', (project_id, 'project_spec'))
    atoms = db.query('SELECT * FROM requirement_atoms WHERE project_id = ? ORDER BY paragraph_id, ordinal', (project_id,))
    atoms_by_paragraph = defaultdict(list)
    for atom in atoms:
        atoms_by_paragraph[atom['paragraph_id']].append(atom)
    summary = {'run_id': run_id, 'project_id': project_id, 'compatibility_violations': compatibility_violations, 'offer_conflicts': offer_conflicts, 'power_report': power_report, 'paragraphs': []}
    for para in paragraphs:
        atom_results = []
        para_verdicts = []
        for atom in atoms_by_paragraph.get(para['id'], []):
            verdict, statement, evidence, confidence = _evaluate_atom(db, project_id, atom, offer_map, compatibility_violations, scope_mode)
            rec = VerdictRecord(id=new_id('vr'), run_id=run_id, project_id=project_id, paragraph_id=para['id'], atom_id=atom['id'], verdict=verdict, statement=statement, confidence=confidence, evidence_json=json_dumps(evidence))
            db.insert_record('verdict_records', rec)
            atom_results.append({'atom_id': atom['id'], 'text': atom['text'], 'axis_a': atom['axis_a'], 'axis_b': atom['axis_b'], 'axis_c': atom['axis_c'], 'axis_d': atom['axis_d'], 'verdict': verdict, 'statement': statement, 'evidence': evidence, 'confidence': confidence})
            para_verdicts.append(verdict)
        paragraph_verdict = _aggregate_para_verdict(para_verdicts)
        summary['paragraphs'].append({'paragraph_id': para['id'], 'paragraph_ref': para['paragraph_ref'], 'text': para['text'], 'paragraph_verdict': paragraph_verdict, 'atoms': atom_results})
    return summary


def _build_offer_map(offer_terms):
    result = defaultdict(list)
    for term in offer_terms:
        result[term['subject']].append(term)
    return result


def _derive_spec_requirements(db: Database, project_id: str) -> dict:
    atoms = db.query('SELECT * FROM requirement_atoms WHERE project_id = ?', (project_id,))
    out = {'isolator_required_every_detector': False}
    for atom in atoms:
        txt = atom['text'].lower()
        if 'isolator' in txt and ('each detector' in txt or 'detector bases' in txt or 'all initiating devices' in txt):
            out['isolator_required_every_detector'] = True
    return out


def _evaluate_atom(db: Database, project_id: str, atom, offer_map, compatibility_violations, scope_mode):
    route = route_installation_atom(scope_mode, atom['text'])
    if atom['axis_a'] in {'INSTALLATION_MOUNTING', 'CABLING_CONTAINMENT'}:
        if route:
            return route.verdict, route.note or 'By others.', [{'type': 'scope_mode', 'value': scope_mode}], 0.99
        if _is_excluded(offer_map, 'installation') or _is_excluded(offer_map, 'wiring') or _is_excluded(offer_map, 'conduiting'):
            return 'BY_OTHERS', 'Installation, wiring or containment is excluded from our scope and is by MEP contractor / others.', [{'type': 'offer', 'subject': 'installation'}], 0.95
    if atom['axis_a'] == 'WARRANTY_MAINTENANCE':
        return _evaluate_warranty_or_maintenance(atom, offer_map)
    if atom['axis_a'] == 'DOCUMENTATION_HANDOVER':
        if _is_included(offer_map, 'programming') or _is_included(offer_map, 'testing_commissioning'):
            return 'COMPLY_WITH_NOTE', 'Can comply subject to standard submittal and handover deliverables under the project documentation process.', [{'type': 'offer_subjects', 'value': ['programming', 'testing_commissioning']}], 0.72
        return 'INSUFFICIENT_EVIDENCE', 'Documentation deliverable is not fully proven from current offer/QBOQ alone.', [], 0.45
    if atom['axis_a'] == 'TESTING_COMMISSIONING':
        if _is_included(offer_map, 'testing_commissioning'):
            return 'COMPLY', 'Testing and commissioning are included in the offer scope.', [{'type': 'offer_subject', 'value': 'testing_commissioning'}], 0.9
        return 'INSUFFICIENT_EVIDENCE', 'Testing / commissioning inclusion is not proven by current offer terms.', [], 0.45
    if atom['axis_a'] == 'PROGRAMMING_SOFTWARE':
        if _has_conflict(db, project_id, 'programming'):
            return 'NEEDS_CLARIFICATION', 'Programming is both included and excluded in the offer; commercial clarification is required before a clean compliance statement can be issued.', [{'type': 'offer_conflict', 'subject': 'programming'}], 0.98
        if _is_included(offer_map, 'programming'):
            return 'COMPLY', 'Programming is included in the offer scope.', [{'type': 'offer_subject', 'value': 'programming'}], 0.9
        if _is_excluded(offer_map, 'programming'):
            return 'NOT_COMPLY', 'Programming is excluded from the current offer scope.', [{'type': 'offer_subject', 'value': 'programming'}], 0.9
    if atom['axis_a'] in {'DETECTION_DEVICES', 'MANUAL_INITIATION', 'NOTIFICATION_EVACUATION', 'PANELS_WORKSTATIONS', 'NETWORK_PROTOCOL', 'INTERFACES_CONTROLS', 'POWER_ELECTRICAL', 'TELEPHONE_COMMUNICATION'}:
        return _evaluate_product_or_capability(db, project_id, atom, compatibility_violations)
    if atom['axis_a'] == 'CODES_STANDARDS':
        evidence = _find_standard_support(db, project_id, atom)
        if evidence:
            return 'COMPLY', 'Selected solution provides evidence aligned to the referenced standard/listing.', evidence, 0.8
        return 'INSUFFICIENT_EVIDENCE', 'No authoritative listing or standard evidence was retrieved for the referenced clause.', [], 0.5
    return 'INSUFFICIENT_EVIDENCE', 'No deterministic evidence rule matched this atom; engineer review is recommended.', [], 0.35


def _evaluate_warranty_or_maintenance(atom, offer_map):
    text = atom['text'].lower()
    months_required = _extract_months(text)
    warranty_terms = offer_map.get('warranty', [])
    maintenance_terms = offer_map.get('maintenance', [])
    if 'maintenance' in text and any(t['operator'] == 'SEPARATE_CONTRACT' for t in maintenance_terms):
        return 'NOT_COMPLY', 'Maintenance during the warranty period is not included in the current offer and is treated as a separate contract.', [{'type': 'offer_subject', 'value': 'maintenance'}], 0.92
    if months_required is not None and warranty_terms:
        declared = _term_months(warranty_terms)
        basis = warranty_terms[0]['basis']
        if basis == 'DELIVERY' and ('taking over' in text or 'substantial completion' in text):
            return 'NOT_COMPLY', f'Offer warranty is {declared} months from delivery, while the specification requires warranty linked to taking over / substantial completion.', [{'type': 'offer_subject', 'value': 'warranty'}], 0.95
        if declared is not None and declared >= months_required:
            return 'COMPLY', f'Offer warranty period of {declared} months meets or exceeds the required duration.', [{'type': 'offer_subject', 'value': 'warranty'}], 0.9
        if declared is not None and declared < months_required:
            return 'NOT_COMPLY', f'Offer warranty period of {declared} months is less than the specified requirement of {months_required} months.', [{'type': 'offer_subject', 'value': 'warranty'}], 0.95
    if warranty_terms:
        return 'COMPLY_WITH_NOTE', 'Offer contains a warranty clause, but the exact clause-to-basis match should be checked during commercial review.', [{'type': 'offer_subject', 'value': 'warranty'}], 0.7
    return 'INSUFFICIENT_EVIDENCE', 'Warranty / maintenance commitment is not proven from the current offer.', [], 0.45


def _evaluate_product_or_capability(db: Database, project_id: str, atom, compatibility_violations):
    text = atom['text'].lower()
    for violation in compatibility_violations:
        if violation.get('code') == 'PROTOCOL_MIX' and any(k in text for k in ['protocol', 'idnet', 'mx']):
            return 'NOT_COMPLY', violation['message'], [violation], 0.99
        if violation.get('code') == 'ISOLATOR_REQUIREMENT' and 'isolator' in text:
            return 'NOT_COMPLY', violation['message'], [violation], 0.97
        if violation.get('code') == 'HOST_PANEL_MISMATCH' and any(k in text for k in ['panel', 'module', 'loop card', 'network card', 'rs 232', 'bacnet']):
            return 'NOT_COMPLY', violation['message'], [violation], 0.98
    evidence = _lexical_product_evidence(db, project_id, atom)
    if evidence:
        # hard negative for explicit no-paging in evidence
        if 'paging' in text and any('false' == ev.get('fact_value') and ev.get('fact_key') == 'paging_microphone' for ev in evidence if ev.get('type') == 'product_fact'):
            return 'NOT_COMPLY', 'Selected equipment evidence indicates that paging microphone functionality is not provided.', evidence, 0.97
        if ('voice evacuation' in text or 'speaker' in text) and any(ev.get('fact_key') == 'voice_evacuation' and ev.get('fact_value') == 'true' for ev in evidence if ev.get('type') == 'product_fact'):
            return 'COMPLY', 'Selected QBOQ and product evidence support the required voice / speaker functionality.', evidence, 0.88
        if 'firefighter' in text and 'telephone' in text and any(ev.get('fact_key') == 'firefighters_telephone' and ev.get('fact_value') == 'true' for ev in evidence if ev.get('type') == 'product_fact'):
            return 'COMPLY', 'Selected QBOQ and product evidence support firefighter telephone functionality.', evidence, 0.88
        if 'bacnet' in text or 'bms' in text:
            if any(ev.get('fact_key') == 'bacnet' and ev.get('fact_value') == 'true' for ev in evidence if ev.get('type') == 'product_fact'):
                return 'COMPLY', 'Selected QBOQ and product evidence support BACnet / BMS integration capability.', evidence, 0.88
        if 'isolator' in text:
            if any(ev.get('fact_key') in {'built_in_isolator', 'isolator_base'} and ev.get('fact_value') == 'true' for ev in evidence if ev.get('type') == 'product_fact'):
                return 'COMPLY', 'Selected QBOQ and product evidence support isolator compliance.', evidence, 0.9
        return 'COMPLY_WITH_NOTE', 'Relevant product evidence was retrieved for this clause. Engineer should confirm the final clause wording against the datasheet/manual snippet.', evidence, 0.7
    return 'INSUFFICIENT_EVIDENCE', 'No strong product / manufacturer evidence was retrieved for this atom.', [], 0.4


def _find_standard_support(db: Database, project_id: str, atom):
    standards = json_loads(atom['standards_json'], []) or []
    evidence = []
    for std in standards:
        rows = db.query('SELECT * FROM product_facts WHERE project_id = ? AND fact_key = ? AND UPPER(fact_value) = UPPER(?) LIMIT 5', (project_id, 'standard', std))
        for row in rows:
            evidence.append({'type': 'product_fact', 'part_number': row['part_number'], 'fact_key': row['fact_key'], 'fact_value': row['fact_value'], 'chunk_id': row['chunk_id']})
    return evidence


def _lexical_product_evidence(db: Database, project_id: str, atom):
    keywords = set(re.findall(r'[A-Za-z0-9_+.-]+', atom['text'].lower()))
    scored = []
    for row in db.query('SELECT * FROM product_facts WHERE project_id = ?', (project_id,)):
        hay = ' '.join([row['part_number'], row['fact_key'] or '', row['fact_value'] or '', row['protocol_family'] or '', row['panel_family'] or '']).lower()
        score = sum(1 for kw in keywords if len(kw) > 2 and kw in hay)
        if score:
            scored.append((score, row))
    scored.sort(key=lambda x: (-x[0], x[1]['part_number']))
    out = []
    for score, row in scored[:8]:
        out.append({'type': 'product_fact', 'part_number': row['part_number'], 'fact_key': row['fact_key'], 'fact_value': row['fact_value'], 'chunk_id': row['chunk_id'], 'score': score})
    return out


def _aggregate_para_verdict(verdicts):
    if not verdicts:
        return 'NO_ATOMS'
    if 'NOT_COMPLY' in verdicts:
        return 'NOT_COMPLY'
    if 'NEEDS_CLARIFICATION' in verdicts:
        return 'NEEDS_CLARIFICATION'
    if 'BY_OTHERS' in verdicts and 'COMPLY' in verdicts:
        return 'PARTIAL_SCOPE_SPLIT'
    if 'BY_OTHERS' in verdicts and all(v in {'BY_OTHERS', 'COMPLY_WITH_NOTE'} for v in verdicts):
        return 'BY_OTHERS'
    if all(v == 'COMPLY' for v in verdicts):
        return 'COMPLY'
    if 'INSUFFICIENT_EVIDENCE' in verdicts:
        return 'INSUFFICIENT_EVIDENCE'
    return verdicts[0]


def _extract_months(text: str):
    m = re.search(r'(\d+)\s*(years?|months?)', text, re.I)
    if not m:
        return None
    value = int(m.group(1))
    unit = m.group(2).lower()
    return value * 12 if unit.startswith('year') else value


def _term_months(terms):
    for term in terms:
        try:
            value = int(term['value_text'])
        except Exception:
            continue
        unit = (term['unit'] or '').lower()
        return value * 12 if unit.startswith('year') else value
    return None


def _is_excluded(offer_map, subject: str) -> bool:
    return any(t['operator'] == 'EXCLUDE' for t in offer_map.get(subject, []))


def _is_included(offer_map, subject: str) -> bool:
    return any(t['operator'] == 'INCLUDE' for t in offer_map.get(subject, []))


def _has_conflict(db: Database, project_id: str, subject: str) -> bool:
    row = db.query_one('SELECT 1 FROM offer_conflicts WHERE project_id = ? AND subject = ? LIMIT 1', (project_id, subject))
    return bool(row)
