from __future__ import annotations

from collections import defaultdict

from .db import Database


def compute_power_and_capacity(db: Database, project_id: str) -> dict:
    items = db.query('SELECT * FROM qboq_items WHERE project_id = ?', (project_id,))
    facts = db.query('SELECT * FROM product_facts WHERE project_id = ?', (project_id,))
    facts_by_part = defaultdict(list)
    for fact in facts:
        facts_by_part[fact['part_number']].append(fact)
    total_points = 0
    standby_ma = 0.0
    alarm_ma = 0.0
    missing = []
    panel_limit = None
    for item in items:
        if item['device_class'] in {'detector', 'manual_station', 'module', 'notification'}:
            total_points += int(item['qty'])
        fset = facts_by_part[item['part_number']]
        s = _numeric_fact(fset, 'standby_current_ma')
        a = _numeric_fact(fset, 'alarm_current_ma')
        if s is None or a is None:
            missing.append(item['part_number'])
        else:
            standby_ma += s * item['qty']
            alarm_ma += a * item['qty']
        if item['device_class'] == 'panel':
            panel_limit = _numeric_fact(fset, 'max_addressable_points') or panel_limit
    checks = []
    if panel_limit is not None:
        checks.append({'check': 'point_capacity', 'status': 'PASS' if total_points <= panel_limit else 'FAIL', 'detail': f'{total_points} selected points versus panel limit {panel_limit}.'})
    return {
        'total_points': total_points,
        'standby_current_ma': round(standby_ma, 2),
        'alarm_current_ma': round(alarm_ma, 2),
        'panel_limit': panel_limit,
        'checks': checks,
        'missing_fact_parts': sorted(set(missing)),
    }


def _numeric_fact(facts, key: str):
    for fact in facts:
        if fact['fact_key'] == key:
            try:
                return float(fact['fact_value'])
            except Exception:
                return None
    return None
