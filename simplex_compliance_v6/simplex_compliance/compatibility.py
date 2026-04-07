from __future__ import annotations

from collections import defaultdict

from .db import Database
from .util import json_loads


def validate_project_compatibility(db: Database, project_id: str, spec_requirements: dict | None = None) -> list[dict]:
    spec_requirements = spec_requirements or {}
    items = db.query('SELECT * FROM qboq_items WHERE project_id = ? ORDER BY line_no', (project_id,))
    facts = db.query('SELECT * FROM product_facts WHERE project_id = ?', (project_id,))
    facts_by_part = defaultdict(list)
    for fact in facts:
        facts_by_part[fact['part_number']].append(fact)
    violations: list[dict] = []
    project_protocol = _determine_project_protocol(items, facts_by_part)
    present_protocols = {p for p in (_item_protocol(x, facts_by_part) for x in items) if p}
    if len(present_protocols) > 1:
        violations.append({'code': 'PROTOCOL_MIX', 'severity': 'HIGH', 'message': f'Multiple protocol families selected in QBOQ: {sorted(present_protocols)}. MX and IDNET must not be mixed without an explicit approved design rule.'})
    if project_protocol:
        for item in items:
            item_protocol = _item_protocol(item, facts_by_part)
            if item_protocol and item_protocol != project_protocol:
                violations.append({'code': 'PROJECT_PROTOCOL_MISMATCH', 'severity': 'HIGH', 'part_number': item['part_number'], 'message': f'Part {item["part_number"]} uses protocol {item_protocol}, but the selected project protocol is {project_protocol}.'})
    selected_host_panels = {x['panel_family'] for x in items if x['device_class'] == 'panel' and x['panel_family']}
    if not selected_host_panels:
        selected_host_panels = {x['host_panel_family'] for x in items if x['host_panel_family']}
    for item in items:
        if item['device_class'] in {'internal_module', 'module'}:
            host_rules = [f['fact_value'] for f in facts_by_part[item['part_number']] if f['fact_key'] == 'host_panel']
            if host_rules:
                for selected_panel in selected_host_panels:
                    if selected_panel and selected_panel not in host_rules:
                        violations.append({'code': 'HOST_PANEL_MISMATCH', 'severity': 'HIGH', 'part_number': item['part_number'], 'message': f'Part {item["part_number"]} is evidenced for host panel(s) {host_rules}, but the selected host panel is {selected_panel}.'})
    if spec_requirements.get('isolator_required_every_detector'):
        detectors = [x for x in items if x['device_class'] == 'detector']
        for det in detectors:
            det_facts = facts_by_part[det['part_number']]
            built_in = any(f['fact_key'] == 'built_in_isolator' and f['fact_value'].lower() == 'true' for f in det_facts)
            has_isolator_base = any(f['fact_key'] == 'isolator_base' and f['fact_value'].lower() == 'true' for f in det_facts)
            if not (built_in or has_isolator_base):
                violations.append({'code': 'ISOLATOR_REQUIREMENT', 'severity': 'HIGH', 'part_number': det['part_number'], 'message': f'Detector {det["part_number"]} does not prove built-in isolator or isolator-base compliance.'})
    return violations


def _determine_project_protocol(items, facts_by_part) -> str | None:
    explicit = [x['protocol_family'] for x in items if x['protocol_family']]
    if explicit:
        return explicit[0]
    for item in items:
        if item['device_class'] == 'panel':
            p = _item_protocol(item, facts_by_part)
            if p:
                return p
    return None


def _item_protocol(item, facts_by_part) -> str | None:
    if item['protocol_family']:
        return item['protocol_family']
    values = [f['fact_value'] for f in facts_by_part[item['part_number']] if f['fact_key'] == 'protocol_family']
    return values[0] if values else None
