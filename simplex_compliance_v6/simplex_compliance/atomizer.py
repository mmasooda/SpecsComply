from __future__ import annotations

import re
from typing import Iterable

from .axis import AXIS_A, AXIS_B, AXIS_C, AXIS_D
from .models import RequirementAtomRecord
from .util import new_id, normalize_space, split_sentences, json_dumps

STANDARD_RE = re.compile(r'\b(?:NFPA\s?\d+[A-Z-]*|UL\s?\d+[A-Z-]*|EN\s?\d+[A-Z-]*|BS\s?EN\s?\d+[A-Z-]*|BS\s?\d+[A-Z-]*|IEC\s?\d+[A-Z-]*|IBC|ADA|FM|LPCB|KSA Civil Defence|Civil Defense)\b', re.I)
NUMBER_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(%|mm²|mm|m|dBA|dB|VDC|VAC|V\(dc\)|V\(ac\)|hours?|yrs?|years?|months?|mS-1|obs/m|candela|cd|points?)', re.I)

AXIS_A_KEYWORDS = {
    'CODES_STANDARDS': ['nfpa', 'ul ', 'en ', 'bs ', 'civil defence', 'ahj', 'listed', 'listing', 'certificate', 'certification'],
    'SCOPE_RESPONSIBILITY': ['scope', 'by others', 'by mep', 'responsibility', 'division of responsibility', 'excluded', 'included'],
    'WARRANTY_MAINTENANCE': ['warranty', 'maintenance', 'response time', 'mttr', 'spare parts', 'support', 'service call', 'service agreement'],
    'INSTALLATION_MOUNTING': ['install', 'mount', 'spacing', 'height', 'fix', 'surface mounted', 'flush mounted', 'first in place', 'protection during construction'],
    'CABLING_CONTAINMENT': ['cable', 'conduit', 'trunking', 'containment', 'wiring', 'fire rated cable', 'earthing', 'grounding', 'joint'],
    'TESTING_COMMISSIONING': ['test', 'commission', 'demonstration', 'witness', 'inspection', 'soak', 'integrated testing'],
    'DOCUMENTATION_HANDOVER': ['submittal', 'shop drawing', 'manual', 'as-built', 'record of completion', 'o&m', 'closeout', 'training manual'],
    'INTERFACES_CONTROLS': ['hvac', 'bms', 'ddc', 'lift', 'elevator', 'door', 'dampers', 'sprinkler', 'pump', 'smoke control', 'security', 'access control', 'cctv'],
    'PANELS_WORKSTATIONS': ['panel', 'repeater', 'annunciator', 'printer', 'workstation', 'command center', 'fcc', 'ecc'],
    'NETWORK_PROTOCOL': ['network', 'bacnet', 'tcp/ip', 'rs 232', 'rs 485', 'protocol', 'idnet', 'mx', 'idnac', 'gateway'],
    'DETECTION_DEVICES': ['smoke detector', 'heat detector', 'beam detector', 'aspirating', 'vesda', 'duct detector', 'multi-sensor', 'photoelectric'],
    'MANUAL_INITIATION': ['manual call point', 'pull station', 'break glass', 'manual station'],
    'NOTIFICATION_EVACUATION': ['strobe', 'horn', 'speaker', 'voice evacuation', 'notification appliance', 'sounder', 'candela', 'intelligibility'],
    'TELEPHONE_COMMUNICATION': ['firefighter', 'fire fighters', 'telephone', 'phone jack', 'master handset', 'area of refuge'],
    'POWER_ELECTRICAL': ['battery', 'charger', 'power supply', 'standby', 'alarm current', 'mains failure', 'ground fault', 'voltage'],
    'PROGRAMMING_SOFTWARE': ['program', 'software', 'backup', 'label', 'cause and effect', 'sensitivity', 'drift compensation', 'logic'],
    'SPECIAL_HAZARD': ['clean agent', 'suppression', 'foam', 'kitchen hood', 'hazardous area', 'gas leak', 'fm200'],
    'BASIS_OF_DESIGN': ['approved manufacturer', 'basis-of-design', 'single manufacturer', 'approved equal'],
    'EXISTING_SYSTEM_CUTOVER': ['existing system', 'cutover', 'maintain existing', 'not in service', 'temporary guard service'],
    'ADMIN_CONTRACTUAL': ['contract', 'general conditions', 'permit to work', 'sequencing', 'schedule'],
    'SYSTEM_ARCHITECTURE': ['class a', 'class x', 'addressable', 'l1', 'p1', 'loop capacity', 'pathway', 'spare capacity', 'open protocol'],
}

AXIS_B_KEYWORDS = {
    'INSTALL': ['install', 'mount', 'fix', 'wire'],
    'SUPPLY': ['supply'],
    'SUBMIT': ['submit', 'submittal', 'provide shop drawing'],
    'TEST': ['test', 'inspection'],
    'COMMISSION': ['commission', 'commissioning'],
    'TRAIN': ['train', 'instruction', 'demonstration'],
    'MAINTAIN': ['maintain', 'maintenance', 'service'],
    'CERTIFY': ['certify', 'certificate', 'listed'],
    'COORDINATE': ['coordinate', 'liaise'],
    'SUPERVISE': ['supervision', 'factory trained'],
    'MONITOR_CONTROL': ['monitor', 'control', 'interface', 'shutdown', 'recall', 'start', 'stop'],
    'PROVIDE': ['provide', 'include', 'shall have'],
}

AXIS_C_KEYWORDS = {
    'MEP_CONTRACTOR': ['by mep contractor', 'mep contractor', 'main contractor'],
    'OTHER_DISCIPLINE': ['sprinkler discipline', 'bms discipline', 'owner team', 'by owner', 'pava system by others', 'fire protection system discipline'],
    'AHJ_DEPENDENT': ['authorities having jurisdiction', 'civil defence', 'subject to approval', 'local authority'],
    'SIMPLEX_SUPERVISION': ['supervision of installation'],
    'SIMPLEX_PROGRAM_TNC': ['programming', 'testing & commissioning', 'testing and commissioning'],
}

AXIS_D_RULES = {
    'CODES_STANDARDS': 'LISTING_CERTIFICATE',
    'DETECTION_DEVICES': 'DATASHEET',
    'MANUAL_INITIATION': 'DATASHEET',
    'NOTIFICATION_EVACUATION': 'DATASHEET',
    'PANELS_WORKSTATIONS': 'DATASHEET',
    'NETWORK_PROTOCOL': 'MANUAL',
    'INTERFACES_CONTROLS': 'SHOP_DRAWING',
    'INSTALLATION_MOUNTING': 'METHOD_STATEMENT',
    'CABLING_CONTAINMENT': 'METHOD_STATEMENT',
    'TESTING_COMMISSIONING': 'TEST_REPORT',
    'DOCUMENTATION_HANDOVER': 'SHOP_DRAWING',
    'WARRANTY_MAINTENANCE': 'MAINTENANCE_CONTRACT',
    'SCOPE_RESPONSIBILITY': 'QBOQ_OFFER',
    'BASIS_OF_DESIGN': 'SPECGEN_REFERENCE',
}


def classify_axis_a(text: str) -> str:
    lowered = text.lower()
    best = ('ADMIN_CONTRACTUAL', 0)
    for code, keys in AXIS_A_KEYWORDS.items():
        score = sum(1 for k in keys if k in lowered)
        if score > best[1]:
            best = (code, score)
    return best[0]


def classify_axis_b(text: str) -> str:
    lowered = text.lower()
    for code, keys in AXIS_B_KEYWORDS.items():
        if any(k in lowered for k in keys):
            return code
    return 'COMPLY'


def classify_axis_c(text: str, axis_a: str) -> str:
    lowered = text.lower()
    for code, keys in AXIS_C_KEYWORDS.items():
        if any(k in lowered for k in keys):
            return code
    if axis_a in {'INSTALLATION_MOUNTING', 'CABLING_CONTAINMENT'}:
        return 'UNASSIGNED'
    return 'SIMPLEX_SUPPLY'


def classify_axis_d(text: str, axis_a: str) -> str:
    return AXIS_D_RULES.get(axis_a, 'ENGINEERING_REVIEW')


def extract_numeric(text: str):
    m = NUMBER_RE.search(text)
    if not m:
        return None, None
    return m.group(1), m.group(2)


def split_requirement_atoms(text: str) -> list[str]:
    raw = text.replace('•', '\n- ')
    raw = re.sub(r'\s+\-\s+', '\n- ', raw)
    raw = re.sub(r'(?m)^\s*(\d+\)|\d+\.|[a-zA-Z]\)|[-*])\s+', '\n', raw)
    blocks = [b.strip() for b in raw.split('\n') if b.strip()]
    atoms: list[str] = []
    for block in blocks:
        sentences = split_sentences(block)
        if not sentences:
            continue
        if len(sentences) == 1:
            atoms.append(sentences[0])
            continue
        # Preserve long declarative segments as separate atoms.
        for sent in sentences:
            sent = sent.strip()
            if sent:
                atoms.append(sent)
    return atoms or [normalize_space(text)]


def atomize_paragraph(project_id: str, paragraph_id: str, text: str) -> list[RequirementAtomRecord]:
    atoms = []
    for idx, atom_text in enumerate(split_requirement_atoms(text), start=1):
        normalized = normalize_space(atom_text)
        axis_a = classify_axis_a(normalized)
        axis_b = classify_axis_b(normalized)
        axis_c = classify_axis_c(normalized, axis_a)
        axis_d = classify_axis_d(normalized, axis_a)
        value, unit = extract_numeric(normalized)
        standards = sorted(set(STANDARD_RE.findall(normalized)))
        needs_visual = 1 if any(k in normalized.lower() for k in ['diagram', 'clearance', 'table', 'spacing', 'battery calculation', 'terminal block']) else 0
        atoms.append(
            RequirementAtomRecord(
                id=new_id('atom'),
                project_id=project_id,
                paragraph_id=paragraph_id,
                ordinal=idx,
                text=normalized,
                normalized_text=normalized.lower(),
                axis_a=axis_a,
                axis_b=axis_b,
                axis_c=axis_c,
                axis_d=axis_d,
                subject_entity=_infer_subject(normalized),
                attribute_name=_infer_attribute(normalized),
                operator='=',
                value_text=value,
                unit=unit,
                standards_json=json_dumps(standards),
                needs_visual=needs_visual,
            )
        )
    return atoms


def _infer_subject(text: str) -> str | None:
    lowered = text.lower()
    subject_map = {
        'detector': ['smoke detector', 'heat detector', 'multi-sensor', 'detector'],
        'manual_call_point': ['manual call point', 'pull station', 'manual station'],
        'panel': ['control panel', 'facp', 'panel', 'repeater'],
        'notification': ['speaker', 'sounder', 'strobe', 'horn'],
        'telephone': ['telephone', 'phone jack', 'handset'],
        'battery': ['battery', 'charger', 'power supply'],
        'interface': ['interface', 'relay', 'monitor module', 'control module'],
        'documentation': ['manual', 'shop drawing', 'submittal', 'record of completion'],
        'warranty': ['warranty', 'maintenance', 'service'],
    }
    for subject, keywords in subject_map.items():
        if any(k in lowered for k in keywords):
            return subject
    return None


def _infer_attribute(text: str) -> str | None:
    lowered = text.lower()
    if 'isolator' in lowered:
        return 'isolator'
    if 'bacnet' in lowered:
        return 'bacnet'
    if 'fighter' in lowered and 'telephone' in lowered:
        return 'firefighters_telephone'
    if 'warranty period' in lowered or 'warranty' in lowered:
        return 'warranty_period'
    if 'response time' in lowered:
        return 'response_time'
    if 'mttr' in lowered:
        return 'mttr'
    if 'sound level' in lowered or 'dba' in lowered:
        return 'sound_level'
    if 'battery' in lowered:
        return 'battery_autonomy'
    if 'loop' in lowered and 'capacity' in lowered:
        return 'loop_capacity'
    if 'protocol' in lowered or 'idnet' in lowered or 'mx' in lowered:
        return 'protocol_family'
    return None
