"""Extract electrical data (current draw) from datasheet blocks for battery calculations.

Parses standby/supervisory and alarm current values from OCR'd specification tables.
Uses Grok API for complex table parsing with local regex as fallback.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

# Common current patterns in Simplex datasheets
CURRENT_PATTERNS = [
    # "Supervisory current | 270 μA"
    (re.compile(r'(?:supervisory|standby|quiescent|normal)\s*(?:current|draw)[\s|:]+(\d+\.?\d*)\s*(μA|uA|mA|A)', re.I), 'standby'),
    # "Alarm current | 45 mA"
    (re.compile(r'(?:alarm|active|max(?:imum)?)\s*(?:current|draw)[\s|:]+(\d+\.?\d*)\s*(μA|uA|mA|A)', re.I), 'alarm'),
    # "Current: standby 0.3 mA, alarm 6.0 mA"
    (re.compile(r'standby\s*[:=]?\s*(\d+\.?\d*)\s*(μA|uA|mA|A)', re.I), 'standby'),
    (re.compile(r'alarm\s*[:=]?\s*(\d+\.?\d*)\s*(μA|uA|mA|A)', re.I), 'alarm'),
    # Table format: "| 270 μA | 45 mA |" near "Supv." and "Alarm" headers
    (re.compile(r'Supv\.?\s*\|\s*(\d+\.?\d*)\s*(μA|uA|mA)', re.I), 'standby'),
]

VOLTAGE_PATTERNS = [
    (re.compile(r'(?:operating|input)\s*voltage[\s|:]+(\d+\.?\d*)\s*(?:to|-)\s*(\d+\.?\d*)\s*(?:VDC|V)', re.I), 'voltage_range'),
    (re.compile(r'(?:nominal|rated)\s*(?:voltage)?[\s|:]+(\d+\.?\d*)\s*(?:VDC|V)', re.I), 'voltage_nominal'),
]

# Part number patterns
PART_RE = re.compile(r'\b(\d{4}-\d{4})\b')


def _to_ma(value: float, unit: str) -> float:
    """Convert current value to milliamps."""
    unit = unit.lower().replace('μ', 'u')
    if unit in ('ua', 'μa'):
        return value / 1000.0
    if unit == 'a':
        return value * 1000.0
    return value  # already mA


def extract_electrical_from_kb(pg_db, org_id: str, grok_key: str = None) -> dict:
    """Extract electrical data from all doc_blocks that contain current/voltage info."""
    blocks = pg_db.query(
        "SELECT block_id, document_id, text, part_number_refs FROM doc_blocks "
        "WHERE organisation_id = %s AND ("
        "  text ILIKE '%%alarm current%%' OR text ILIKE '%%standby current%%' "
        "  OR text ILIKE '%%supervisory current%%' OR text ILIKE '%%quiescent%%' "
        "  OR (text ILIKE '%%ma%%' AND text ILIKE '%%current%%')  "
        "  OR (text ILIKE '%%μA%%' AND (text ILIKE '%%alarm%%' OR text ILIKE '%%supv%%'))"
        ") ORDER BY document_id",
        (org_id,),
    )
    logger.info('Found %d blocks with electrical data', len(blocks))

    extracted = {}  # part_number -> {standby_ma, alarm_ma, ...}

    for block in blocks:
        text = block['text']
        parts = block['part_number_refs'] or PART_RE.findall(text)
        if not parts:
            # Try to get part from same document's other blocks
            doc_parts = pg_db.query(
                "SELECT DISTINCT unnest(part_number_refs) AS pn FROM doc_blocks "
                "WHERE document_id = %s AND part_number_refs IS NOT NULL AND part_number_refs != '{}' LIMIT 5",
                (block['document_id'],),
            )
            parts = [p['pn'] for p in doc_parts]

        if not parts:
            continue

        # Try regex extraction first
        standby_ma = None
        alarm_ma = None

        for pattern, ptype in CURRENT_PATTERNS:
            match = pattern.search(text)
            if match:
                try:
                    value = float(match.group(1))
                    unit = match.group(2)
                    ma = _to_ma(value, unit)
                    if ptype == 'standby' and standby_ma is None:
                        standby_ma = ma
                    elif ptype == 'alarm' and alarm_ma is None:
                        alarm_ma = ma
                except (ValueError, IndexError):
                    pass

        # If regex didn't find both, try Grok for complex tables
        if (standby_ma is None or alarm_ma is None) and grok_key and len(text) > 50:
            grok_result = _parse_with_grok(text, grok_key)
            if grok_result:
                if standby_ma is None and grok_result.get('standby_ma'):
                    standby_ma = grok_result['standby_ma']
                if alarm_ma is None and grok_result.get('alarm_ma'):
                    alarm_ma = grok_result['alarm_ma']

        if standby_ma is not None or alarm_ma is not None:
            for part in parts:
                if part not in extracted or (standby_ma and alarm_ma):
                    extracted[part] = {
                        'part_number': part,
                        'standby_current_ma': standby_ma,
                        'alarm_current_ma': alarm_ma,
                        'source_document_id': str(block['document_id']),
                        'block_id': str(block['block_id']),
                        'raw_text': text[:500],
                    }

    # Insert into database
    inserted = 0
    for part, data in extracted.items():
        pg_db.execute(
            'INSERT INTO device_electrical (electrical_id, organisation_id, part_number, '
            'standby_current_ma, alarm_current_ma, source_document_id, block_id, raw_text, confidence) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) '
            'ON CONFLICT (organisation_id, part_number) DO UPDATE SET '
            'standby_current_ma = COALESCE(EXCLUDED.standby_current_ma, device_electrical.standby_current_ma), '
            'alarm_current_ma = COALESCE(EXCLUDED.alarm_current_ma, device_electrical.alarm_current_ma)',
            (str(uuid.uuid4()), org_id, data['part_number'],
             data['standby_current_ma'], data['alarm_current_ma'],
             data['source_document_id'], data['block_id'],
             data['raw_text'], 0.7),
        )
        inserted += 1

    logger.info('Extracted electrical data for %d parts', inserted)
    return {'parts_extracted': inserted, 'blocks_scanned': len(blocks)}


def _parse_with_grok(text: str, grok_key: str) -> dict | None:
    """Use Grok to parse complex electrical specification tables."""
    try:
        prompt = f"""Extract ONLY the standby/supervisory current and alarm current from this fire alarm datasheet text.
Reply ONLY as JSON: {{"standby_ma": <number or null>, "alarm_ma": <number or null>}}
Convert all values to milliamps (mA). If μA, divide by 1000. If A, multiply by 1000.

Text:
{text[:800]}"""

        payload = {
            'model': 'grok-3-mini',  # Use cheaper model for extraction
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0.0,
            'max_tokens': 100,
        }
        body = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request('https://api.x.ai/v1/chat/completions', data=body,
            headers={'Authorization': f'Bearer {grok_key}', 'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        content = data['choices'][0]['message']['content']
        match = re.search(r'\{[^}]+\}', content)
        if match:
            return json.loads(match.group())
    except Exception as exc:
        logger.debug('Grok electrical parse failed: %s', exc)
    return None


def calculate_battery(pg_db, project_id: str, org_id: str,
                      standby_hours: float = 24.0, alarm_minutes: float = 5.0,
                      safety_factor: float = 1.2) -> dict:
    """Calculate battery requirements for a project based on BOQ and electrical data."""
    # Get BOQ items
    boq = pg_db.query('SELECT part_number, description, qty FROM boq_items WHERE project_id = %s', (project_id,))
    if not boq:
        return {'error': 'No BOQ items found'}

    # Get electrical data
    parts = list(set(b['part_number'] for b in boq))
    placeholders = ','.join(['%s'] * len(parts))
    elec = pg_db.query(
        f'SELECT * FROM device_electrical WHERE part_number IN ({placeholders}) AND organisation_id = %s',
        (*parts, org_id),
    )
    elec_map = {e['part_number']: e for e in elec}

    # Default currents for common device types (when datasheet extraction fails)
    DEFAULTS = {
        'detector': {'standby': 0.3, 'alarm': 6.0},
        'base': {'standby': 0.0, 'alarm': 0.0},  # Powered through detector
        'mcp': {'standby': 0.35, 'alarm': 5.5},
        'module': {'standby': 0.35, 'alarm': 5.0},
        'notification': {'standby': 0.0, 'alarm': 70.0},
        'speaker': {'standby': 0.0, 'alarm': 45.0},
        'strobe': {'standby': 0.0, 'alarm': 110.0},
        'repeater': {'standby': 150.0, 'alarm': 200.0},
        'isolator': {'standby': 0.27, 'alarm': 0.27},
        'facp': {'standby': 350.0, 'alarm': 500.0},
        'panel': {'standby': 350.0, 'alarm': 500.0},
        'accessory': {'standby': 0.1, 'alarm': 1.0},
        'power_supply': {'standby': 0.0, 'alarm': 0.0},
        'cable': {'standby': 0.0, 'alarm': 0.0},
    }

    breakdown = []
    total_standby = 0.0
    total_alarm = 0.0

    for item in boq:
        pn = item['part_number']
        qty = item['qty'] or 1
        desc = item['description'].lower()

        # Get electrical data from KB or defaults
        if pn in elec_map:
            standby = elec_map[pn]['standby_current_ma'] or 0
            alarm = elec_map[pn]['alarm_current_ma'] or 0
            source = 'datasheet'
        else:
            # Infer device type for defaults
            dev_type = 'accessory'
            for dtype, kws in [
                ('detector', ['detector', 'sensor', 'photo', 'heat', 'multi']),
                ('base', ['base']),
                ('mcp', ['call point', 'pull station', 'mcp']),
                ('module', ['module', 'iam', 'relay']),
                ('notification', ['horn', 'sounder']),
                ('speaker', ['speaker']),
                ('strobe', ['strobe', 'light']),
                ('repeater', ['repeater', 'annunciator']),
                ('isolator', ['isolator']),
                ('facp', ['4100es', 'control panel', 'facp']),
                ('panel', ['panel']),
            ]:
                if any(kw in desc for kw in kws):
                    dev_type = dtype
                    break
            defaults = DEFAULTS.get(dev_type, DEFAULTS['accessory'])
            standby = defaults['standby']
            alarm = defaults['alarm']
            source = f'default ({dev_type})'

        line_standby = standby * qty
        line_alarm = alarm * qty
        total_standby += line_standby
        total_alarm += line_alarm

        breakdown.append({
            'part_number': pn,
            'description': item['description'][:80],
            'qty': qty,
            'standby_ma': round(standby, 3),
            'alarm_ma': round(alarm, 3),
            'total_standby_ma': round(line_standby, 1),
            'total_alarm_ma': round(line_alarm, 1),
            'source': source,
        })

    # Battery calculation: AH = (standby_A * hours) + (alarm_A * minutes/60) * safety
    standby_ah = (total_standby / 1000.0) * standby_hours
    alarm_ah = (total_alarm / 1000.0) * (alarm_minutes / 60.0)
    required_ah = (standby_ah + alarm_ah) * safety_factor

    # Recommend battery
    if required_ah <= 7:
        battery = '2x 12V 7Ah SLA batteries'
    elif required_ah <= 18:
        battery = '2x 12V 18Ah SLA batteries'
    elif required_ah <= 26:
        battery = '2x 12V 26Ah SLA batteries'
    elif required_ah <= 40:
        battery = '2x 12V 40Ah SLA batteries'
    elif required_ah <= 65:
        battery = '2x 12V 65Ah SLA batteries'
    elif required_ah <= 100:
        battery = '2x 12V 100Ah SLA batteries'
    else:
        battery = f'External battery cabinet required: 2x 12V {int(required_ah * 1.1)}Ah minimum'

    calc_id = str(uuid.uuid4())
    pg_db.execute(
        'INSERT INTO battery_calculations (calc_id, project_id, organisation_id, '
        'standby_hours, alarm_minutes, safety_factor, '
        'total_standby_current_ma, total_alarm_current_ma, required_ah, '
        'recommended_battery, device_breakdown) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)',
        (calc_id, project_id, org_id,
         standby_hours, alarm_minutes, safety_factor,
         round(total_standby, 1), round(total_alarm, 1), round(required_ah, 2),
         battery, json.dumps(breakdown)),
    )

    result = {
        'calc_id': calc_id,
        'standby_hours': standby_hours,
        'alarm_minutes': alarm_minutes,
        'safety_factor': safety_factor,
        'total_standby_current_ma': round(total_standby, 1),
        'total_alarm_current_ma': round(total_alarm, 1),
        'standby_ah': round(standby_ah, 2),
        'alarm_ah': round(alarm_ah, 2),
        'required_ah': round(required_ah, 2),
        'recommended_battery': battery,
        'device_count': len(breakdown),
        'breakdown': breakdown,
    }
    logger.info('Battery calculation: %.1f mA standby, %.1f mA alarm → %.1f Ah required → %s',
                total_standby, total_alarm, required_ah, battery)
    return result
