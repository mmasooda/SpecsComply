"""Grok-powered compliance engine v2 — with KB evidence, multi-pass, UNCERTAIN handling.

Implements the architecture from simplex_claude.jsx:
  Pass 1: Section-by-section evaluation with KB evidence + BOQ
  Pass 2: Re-query UNCERTAIN items with full context
  Validation: Verify cited part numbers exist in BOQ
  Post-process: Fix BS EN 54 hallucinations

Uses PostgreSQL KB (product_facts, device_electrical) to ground Grok's answers.
Integrates terminology_bridge for industry synonym matching.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
import urllib.request
import uuid
from collections import Counter
from pathlib import Path

from .terminology_bridge import (
    FIRE_ALARM_SYNONYMS,
    SYNONYM_LOOKUP,
    TERMINOLOGY_REFERENCE,
    enrich_boq_item,
    enrich_full_boq,
    generate_terminology_reference,
)

logger = logging.getLogger(__name__)

GROK_URL = 'https://api.x.ai/v1/chat/completions'
GROK_MODEL = os.getenv('GROK_MODEL', 'grok-4.20-0309-non-reasoning')

# ============================================================
# Fire Alarm Industry Abbreviation Map
# ============================================================
# Used to expand terse BOQ descriptions so Grok can match them to spec requirements.
FA_ABBREVIATIONS = {
    'FFT': 'Fire Fighters Telephone (FFT)',
    'ASD': 'Aspirating Smoke Detector / Air Sampling Detection (ASD)',
    'MCP': 'Manual Call Point (MCP)',
    'WP': 'Weatherproof (WP)',
    'NAC': 'Notification Appliance Circuit (NAC)',
    'ZAM': 'Zone Alarm Module (ZAM)',
    'FACP': 'Fire Alarm Control Panel (FACP)',
    'MFACP': 'Main Fire Alarm Control Panel (MFACP)',
    'SLC': 'Signaling Line Circuit (SLC)',
    'IDC': 'Initiating Device Circuit (IDC)',
    'EOL': 'End of Line (EOL)',
    'IFU': 'Interface Unit (IFU)',
    'VESDA': 'Very Early Smoke Detection Apparatus (VESDA)',
    'Conv': 'Conventional',
    'Addr': 'Addressable',
    'Det': 'Detector',
    'Iso': 'Isolator',
}

# Extended device capability descriptions for known Simplex part number prefixes.
# These help Grok understand what each part actually does.
PART_CAPABILITIES = {
    '4100ES': 'Simplex 4100ES Fire Alarm Control Panel — supports MX/IDNET loops, voice evacuation, '
              'fire fighters telephone (FFT), NAC circuits, network cards, amplifiers, paging, All-Call, '
              'master microphone, master telephone handset, cloud monitoring, BACnet integration',
    '4603-9101': 'Simplex 4603-9101 Remote Annunciator / Repeater Panel — LCD display, mirrors FACP status',
    '4098-5265': 'Simplex 4098-5265 Addressable Multi-Criteria Detector (photo/thermal/CO) with built-in isolator — TrueAlarm',
    '4098-5266': 'Simplex 4098-5266 Addressable Photoelectric Smoke Detector with built-in isolator — TrueAlarm',
    '4098-5268': 'Simplex 4098-5268 Addressable Multi-Criteria Detector with CO sensor and built-in isolator — TrueAlarm',
    '4098-5601': 'Simplex 4098-5601 Conventional Photoelectric Smoke Detector',
    '4098-5209': 'Simplex 4098-5209 Addressable Sounder Base — loop-powered, mounts under detector',
    '4098-5260': 'Simplex 4098-5260 Standard Mounting Base for addressable detectors',
    '4098-5207': 'Simplex 4098-5207 Standard Base for conventional detectors',
    '4099-5208': 'Simplex 4099-5208 Addressable Manual Call Point (MCP) with built-in isolator — indoor',
    '4099-5209': 'Simplex 4099-5209 Weatherproof (WP) Manual Call Point (MCP) with built-in isolator — outdoor/wet areas',
    '4090-5201': 'Simplex 4090-5201 Addressable Monitor Module — monitors one zone of conventional detectors or dry contacts',
    '4090-5203': 'Simplex 4090-5203 Addressable Relay/Control Module — controls one device (dampers, doors, shutdowns, etc.)',
    '4090-5205': 'Simplex 4090-5205 Zone Alarm Module (ZAM) — monitors one conventional zone alarm circuit',
    '4090-5206': 'Simplex 4090-5206 Addressable Line Isolator Module — isolates SLC segments for fault tolerance',
    '4906-9131': 'Simplex 4906-9131 Weatherproof Horn Strobe / Horn Flasher — outdoor notification appliance',
    '4906-9154': 'Simplex 4906-9154 Ceiling Mount Speaker Strobe / Speaker Flasher — voice evacuation + visual alert',
    '4906-9151': 'Simplex 4906-9151 Wall Mount Speaker Strobe / Speaker Flasher — voice evacuation + visual alert',
    '4902-9716': 'Simplex 4902-9716 Wall Mount Speaker — voice evacuation speaker',
    '4902-9721': 'Simplex 4902-9721 Ceiling Mount Speaker — voice evacuation speaker',
    '2084-9001': 'Simplex 2084-9001 Remote Fire Fighters Telephone Phone Jack — wall-mounted station for two-way FFT communication',
    '2084-9004': 'Simplex 2084-9004 Fire Fighters Telephone (FFT) Handset with Back Box — two-way emergency communication',
    '2098-9808': 'Simplex 2098-9808 Remote Alarm Indicator (LED) — remote annunciation for concealed detectors',
    '4009-9301': 'Simplex 4009-9301 NAC Extender / Power Booster — extends notification appliance circuit power capacity',
    # ── Non-standard part numbers ──
    'VEP': 'VEP Aspirating Smoke Detector (ASD) — 4 Pipe VESDA/ASD system with sampling pipes and fittings, '
           'provides very early smoke detection via air sampling. Also known as Air Sampling Smoke Detection.',
    '6010-300': 'Simplex 6010-300 Beam Detector with Interface Module — projected beam smoke detector for '
                'large open areas (warehouses, atriums), reflects infrared beam to detect smoke.',
    '49WPBB-AVVOWR': '49WPBB-AVVOWR Weatherproof Back Box — mounting enclosure for outdoor/WP horn strobes and flashers. '
                     'Provides IP-rated enclosure for notification appliances in wet/outdoor areas.',
    'EL3RSPK': 'EL3RSPK Weatherproof Wall Mount Speaker — outdoor/WP rated voice evacuation speaker, '
               'used in parking structures, outdoor corridors, and wet areas.',
    'LQ 350': 'Epson LQ 350 Dot Matrix Printer — for fire alarm event logging and report printing at '
              'graphics workstation.',
    '4190': 'Simplex 4190 Graphics Software — fire alarm graphics annunciator software package, '
            'typically includes Dell PC workstation for displaying system floor plans.',
    '4190-8606': 'Simplex 4190-8606 TSW Graphics Annunciator Software — with network card, Dell PC, '
                 'and Epson printer for fire alarm system visualization and management.',
    '4098-5288': 'Simplex 4098-5288 Addressable Smoke Detector with built-in isolator — TrueAlarm photoelectric',
    '4098-5289': 'Simplex 4098-5289 Addressable Heat Detector with built-in isolator — TrueAlarm thermal',
    '4098-5290': 'Simplex 4098-5290 Addressable Triple Sensor Detector with built-in isolator — photo/heat/CO TrueAlarm',
    '4098-5252': 'Simplex 4098-5252 Photoelectric Smoke Sensor Head — TrueAlarm',
    '4098-5214': 'Simplex 4098-5214 Duct Detector Housing — duct mount housing for smoke detection in HVAC ductwork',
    '4098-9714': 'Simplex 4098-9714 Detector Base/Head assembly',
    '4098-9754': 'Simplex 4098-9754 Detector Base/Head assembly',
    '4098-9789': 'Simplex 4098-9789 Detector Base/Head assembly',
    '4098-9793': 'Simplex 4098-9793 Multi/Smoke Detector with Isolator Base',
    '4099-5215': 'Simplex 4099-5215 MX Pull Station Double Action — addressable manual fire alarm pull station',
    '4099-9004': 'Simplex 4099-9004 Manual Call Point — conventional manual call point',
    '4090-5258': 'Simplex 4090-5258 MX Mini IAM — MX addressable interface module, compact form factor',
    '4090-5259': 'Simplex 4090-5259 MX Relay IAM — MX addressable relay interface module',
    '4090-9001': 'Simplex 4090-9001 IFU Monitor Module — interface unit for monitoring external circuits',
    '4090-9002': 'Simplex 4090-9002 IFU Control Module — interface unit for controlling external devices',
    '2084-9014': 'Simplex 2084-9014 Pluggable Fire Fighters Telephone Handset with 5ft Cable',
    '4903-9357': 'Simplex 4903-9357 Wall Mount Speaker with Flasher — voice evacuation + visual notification',
}


def _build_enriched_boq_text(boq_items: list[dict]) -> str:
    """Build a de-duplicated, synonym-enriched BOQ summary for Grok.

    Three-layer enrichment:
      1. Aggregate by part number (de-duplicate zone repeats)
      2. Expand abbreviations + add PART_CAPABILITIES
      3. Apply terminology_bridge synonym matching — adds also_known_as + expanded_description
         so Grok can match "ASD" ↔ "Aspirating Smoke Detector" and "Horn Flasher" ↔ "Visual Notification"
    """
    # Aggregate by part number: sum quantities, keep longest description
    aggregated = {}
    for item in boq_items:
        pn = item['part_number']
        if pn not in aggregated:
            aggregated[pn] = {
                'part_number': pn,
                'description': item['description'],
                'total_qty': 0,
                'device_class': item.get('device_class', ''),
            }
        aggregated[pn]['total_qty'] += int(item['qty'] or 1)
        # Keep the longest description (most detail)
        if len(item['description']) > len(aggregated[pn]['description']):
            aggregated[pn]['description'] = item['description']

    # Build enriched text
    lines = []
    for pn, info in sorted(aggregated.items(), key=lambda x: x[1]['device_class'] or ''):
        desc = info['description']

        # Layer 1: Expand abbreviations in description
        for abbr, expanded in FA_ABBREVIATIONS.items():
            desc = re.sub(rf'\b{re.escape(abbr)}\b', expanded, desc)

        # Layer 2: Add part capability info if available
        capability = PART_CAPABILITIES.get(pn, '')

        # Layer 3: Terminology bridge synonym enrichment
        enriched = enrich_boq_item({'part_number': pn, 'description': desc})
        expanded_desc = enriched.get('expanded_description', '')
        also_known_as = enriched.get('also_known_as', [])

        line = f'{pn} | {desc} | Total Qty: {info["total_qty"]}'
        if capability:
            line += f'\n  → Capability: {capability}'
        if expanded_desc and expanded_desc != desc:
            line += f'\n  → Industry meaning: {expanded_desc}'
        if also_known_as:
            line += f'\n  → Also known as: {", ".join(also_known_as[:8])}'
        lines.append(line)

    return '\n'.join(lines)

SYSTEM_PROMPT = """You are a senior fire alarm systems engineer with 20+ years of hands-on experience with Simplex fire alarm systems by Johnson Controls. You are preparing a specification compliance statement.

## CRITICAL: TERMINOLOGY MATCHING RULES

Fire alarm industry uses many abbreviations, trade names, and alternate terms for the same product. You MUST recognize these equivalences:

**YOU MUST UNDERSTAND THAT:**
- "ASD" = "Aspirating Smoke Detector" = "Aspirating Smoke Detection System" = "Air Sampling Smoke Detector" = "VESDA" = "VEP"
- "Horn Flasher" = "Horn/Strobe" = "Horn Strobe" = "Audible/Visual Notification Appliance" = "Sounder Beacon" = "AV Device" = "Visual Alarm Device" = "Visible Notification Appliance"
- "Flasher" = "Strobe" = "Beacon" = "Visible Notification Appliance" = "Visual Signal" = "Visual Alarm Device"
- "Horn" = "Sounder" = "Audible Notification Appliance" = "Audible Signal"
- "Speaker" = "Voice Speaker" = "Evacuation Speaker" = "Voice Evacuation Speaker" = "PA Speaker"
- "Speaker Flasher" = "Speaker Strobe" = "Speaker with Strobe" = voice + visible notification
- "MCP" = "Manual Call Point" = "Pull Station" = "Manual Station" = "Manual Fire Alarm Box" = "Break Glass"
- "Photo Detector" = "Photoelectric Smoke Detector" = "Optical Smoke Detector" = "PE Detector"
- "Multi-Criteria" = "Multi Sensor" = "Combined Detector" = "Smoke/Heat Detector"
- "MM" = "Monitor Module" = "IAM" = "Addressable Monitor Module" = "Input Module"
- "CM" = "Control Module" = "Relay Module" = "Output Module"
- "FFT" = "Firefighters Telephone" = "Fire Phone" = "Emergency Phone" = "Fire Warden Phone"
- "NRT" = "Network Reporting Terminal" = "Fire Alarm Workstation" = "TrueSite"
- "FACP" = "Fire Alarm Control Panel" = "Main Panel" = "Fire Alarm Control Unit" = "FACU"
- "EOL" = "End of Line Resistor" = "EOLR"
- "FP Cable" = "Fire Proof Cable" = "Fire Rated Cable" = "FP200" = "MICC"
- "DACT" = "Auto Dialer" = "Digital Alarm Communicator Transmitter"
- "NAC" = "Notification Appliance Circuit"
- "SLC" = "Signaling Line Circuit"
- "IDC" = "Initiating Device Circuit"
- "Beam Detector" = "Projected Beam Detector" = "Linear Beam" = "Reflected Beam Detector" = "Optical Beam Detector"
- "Duct Detector" = "Duct Smoke Detector" = "HVAC Detector" = "Air Duct Detector"
- "Door Holder" = "Magnetic Door Holder" = "Door Hold Open" = "Fire Door Holder" = "Door Release"

**MATCHING PROCEDURE — FOLLOW THIS EXACTLY:**
Before marking any item as "Not Comply" or "NOT_IN_OFFER", you MUST:

1. Read the spec requirement and identify WHAT TYPE of device/capability it needs
2. Search the ENTIRE BOQ for ANY item that could fulfill this requirement using ALL possible names
3. Check the "also_known_as" and "expanded_description" and "Capability" fields in the BOQ data
4. Consider whether a combined device satisfies the requirement (e.g., "Horn Flasher" satisfies BOTH audible AND visible requirements)
5. ONLY mark "Not Comply" if you have thoroughly checked and the device type is genuinely absent

**EXAMPLES OF CORRECT MATCHING:**
- Spec: "Aspirating Detector System" / BOQ: "ASD" or "VEP" → COMPLY (same device)
- Spec: "Visible Alarm Devices" or "Visual Notification" / BOQ: "Horn Flasher" or "Speaker Flasher" → COMPLY (flasher = strobe = visible device)
- Spec: "Audible Notification Appliance" / BOQ: "Horn Flasher" or "Sounder" → COMPLY
- Spec: "Voice Evacuation" / BOQ: "Speaker" or "Speaker Flasher" → COMPLY

## COMPLIANCE RULES

1. **NEVER GUESS PART NUMBERS**: Only cite part numbers from the provided BOQ. If unsure, mark "UNCERTAIN".

2. **COMPLIANCE STATUS:**
   - "Comply" = BOQ contains a product that satisfies this requirement. Cite part number.
   - "Partial" = Some aspects met. Typically: comply for material, installation by MEP contractor.
   - "Not Comply" = After thorough search using ALL alternate terminology, required device genuinely not in BOQ.
   - "BY_OTHERS" = Installation/conduit/cabling — by MEP contractor, not in our scope.
   - "NOT_IN_OFFER" = This service/submittal is not included in our quotation.
   - "NOTED" = Instruction noted for programming/commissioning phase.
   - "HEADING" = Section heading, not a requirement.
   - "UNCERTAIN" = Cannot determine. State: "QUESTION: [specific question]"

3. **STANDARDS HONESTY**:
   - Simplex products are UL Listed (UL 268, UL 864 etc.), ULC Listed, CSFM, FM Approved.
   - Simplex products are NOT certified to BS EN 54 series.
   - If spec requires BS EN 54: state "Simplex products are UL Listed. Not separately certified to BS EN 54."

4. **SCOPE AWARENESS**: For SCOPE_1 (supply + supervision + programming + T&C only), ALL physical installation paragraphs should be "BY_OTHERS".

5. **OUTPUT FORMAT**: Respond ONLY in valid JSON array. Each item:
   {"ref":"section/para ref", "verdict":"Comply|Partial|Not Comply|BY_OTHERS|NOT_IN_OFFER|NOTED|HEADING|UNCERTAIN", "simplex_part":"part number or empty", "statement":"brief justification"}

6. **WHEN IN DOUBT — mark UNCERTAIN with QUESTION, never mark "Not Comply" due to terminology mismatch.**"""


def call_grok(prompt: str, grok_key: str, max_tokens: int = 8000) -> str:
    payload = {
        'model': GROK_MODEL,
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': prompt},
        ],
        'temperature': 0.0,
        'max_tokens': max_tokens,
    }
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(GROK_URL, data=body, headers={
        'Authorization': f'Bearer {grok_key}', 'Content-Type': 'application/json',
    }, method='POST')
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read())
    return data['choices'][0]['message']['content']


def run_grok_compliance(pg_db, project_id: str, org_id: str, grok_key: str) -> dict:
    """Run multi-pass Grok compliance with KB evidence grounding."""
    project = pg_db.query_one('SELECT * FROM projects WHERE project_id = %s', (project_id,))
    if not project:
        raise ValueError('Project not found')

    scope = project['scope_of_work'] or 'SCOPE_1'
    panel = project.get('locked_panel_family') or 'Not specified'
    protocol = project.get('locked_protocol') or 'Not specified'

    logger.info('Grok compliance v2: project=%s scope=%s panel=%s', project['name'], scope, panel)

    # Get paragraphs
    paras = pg_db.query(
        'SELECT paragraph_id, paragraph_ref, text, sort_key FROM spec_paragraphs '
        'WHERE project_id = %s ORDER BY sort_key', (project_id,),
    )
    if not paras:
        raise ValueError('No spec paragraphs found. Upload a spec first.')

    # Get BOQ — de-duplicate and enrich with abbreviation expansion + part capabilities
    boq = pg_db.query('SELECT part_number, description, qty, device_class FROM boq_items WHERE project_id = %s ORDER BY line_no', (project_id,))
    boq_parts = {b['part_number'] for b in boq}
    boq_text = _build_enriched_boq_text(boq)

    # ===== KB EVIDENCE GATHERING =====
    kb_evidence = _gather_kb_evidence(pg_db, org_id, boq_parts)

    # Create verdict run
    run_id = str(uuid.uuid4())
    pg_db.execute(
        'INSERT INTO verdict_runs (run_id, project_id, organisation_id, scope_of_work, status) VALUES (%s,%s,%s,%s,%s)',
        (run_id, project_id, org_id, scope, 'running'),
    )

    # ===== PASS 1: Section-by-section evaluation =====
    BATCH_SIZE = 25
    all_results = []
    uncertain_items = []
    counts = Counter()

    for batch_start in range(0, len(paras), BATCH_SIZE):
        batch = paras[batch_start:batch_start + BATCH_SIZE]
        batch_num = batch_start // BATCH_SIZE + 1

        # Match relevant KB evidence to this batch
        batch_text = ''
        for j, p in enumerate(batch):
            ref = p['paragraph_ref'] or ''
            batch_text += f'[{batch_start+j+1}] ({ref}) {p["text"]}\n\n'

        # Build relevant KB evidence for this batch
        batch_kb = _match_kb_to_batch(kb_evidence, [p['text'] for p in batch])

        prompt = f"""## PROJECT
Panel: {panel} (MAIN FACP). 4603-9101 is a REPEATER, not the FACP.
Protocol: {protocol}. Scope: {scope}

## COMPLETE SIMPLEX BOQ (all unique parts with total quantities and synonym expansions):
{boq_text[:8000]}

## KNOWLEDGE BASE EVIDENCE (from official Simplex datasheets):
{batch_kb[:3000]}

{TERMINOLOGY_REFERENCE}

## CRITICAL REMINDERS BEFORE YOU ANSWER:
- "ASD" or "VEP" in the BOQ IS an "Aspirating Smoke Detector" / "Air Sampling System" — do NOT say it is not offered
- "Horn Flasher" or "Horn Strobe" IS a combined audible + visible notification appliance — it satisfies BOTH "audible" AND "visible/visual" alarm requirements
- "Speaker Flasher" IS a combined voice + visible notification appliance
- Speakers (4902-xxxx) and Speaker Flashers (4906-xxxx) ARE voice evacuation notification appliances
- The 4100ES panel INCLUDES fire fighters telephone, voice evacuation amplifiers, master microphone/telephone
- Part 2084-9004 IS an FFT handset. Part 2084-9001 IS a phone jack for FFT
- Part "6010-300" IS a Beam Detector. Part "EL3RSPK" IS a WP Speaker. Part "49WPBB-AVVOWR" IS a WP Back Box
- Check the "Also known as" and "Industry meaning" fields in the BOQ above — they list all equivalent terms
- Search the ENTIRE BOQ before saying "not in BOQ" or "no evidence in BOQ"
- If in doubt, mark "UNCERTAIN" with QUESTION — NEVER mark "Not Comply" due to terminology mismatch

## SPEC PARAGRAPHS TO EVALUATE:
{batch_text}

Evaluate each paragraph against the COMPLETE BOQ above. Return JSON array."""

        logger.info('Pass 1 batch %d (%d paragraphs)', batch_num, len(batch))
        try:
            content = call_grok(prompt, grok_key)
            results = _parse_grok_response(content)

            for k, r in enumerate(results):
                idx = batch_start + k
                if idx < len(paras):
                    para = paras[idx]
                    verdict = r.get('verdict', 'UNCERTAIN')
                    statement = r.get('statement', '')
                    cited_part = r.get('simplex_part', '')

                    # Validate: if Comply but cited part not in BOQ → UNCERTAIN
                    if verdict == 'Comply' and cited_part and cited_part not in boq_parts:
                        verdict = 'UNCERTAIN'
                        statement += f' [FLAGGED: Part {cited_part} not in submitted BOQ]'

                    # Post-process BS EN 54 hallucinations
                    statement = _fix_en54_hallucination(statement)

                    # Normalize verdict names
                    verdict = _normalize_verdict(verdict)
                    counts[verdict] = counts.get(verdict, 0) + 1

                    result_item = {
                        'paragraph_id': str(para['paragraph_id']),
                        'ref': para['paragraph_ref'],
                        'verdict': verdict,
                        'statement': statement,
                        'simplex_part': cited_part,
                        'paragraph_text': para['text'],
                    }
                    all_results.append(result_item)

                    if verdict == 'UNCERTAIN':
                        uncertain_items.append(result_item)

        except Exception as exc:
            logger.warning('Grok batch %d failed: %s', batch_num, exc)
            for k in range(len(batch)):
                idx = batch_start + k
                if idx < len(paras):
                    all_results.append({
                        'paragraph_id': str(paras[idx]['paragraph_id']),
                        'ref': paras[idx]['paragraph_ref'],
                        'verdict': 'UNCERTAIN',
                        'statement': f'Evaluation error: {str(exc)[:100]}',
                        'simplex_part': '',
                        'paragraph_text': paras[idx]['text'],
                    })
                    counts['UNCERTAIN'] = counts.get('UNCERTAIN', 0) + 1

        time.sleep(1)

    # ===== PASS 2: Re-query UNCERTAIN items =====
    if uncertain_items:
        logger.info('Pass 2: Re-evaluating %d uncertain items', len(uncertain_items))
        resolved = _requery_uncertain(uncertain_items, boq_text, kb_evidence, grok_key, panel, protocol, scope)
        # Update results
        uncertain_ids = {u['paragraph_id'] for u in uncertain_items}
        for r in all_results:
            if r['paragraph_id'] in uncertain_ids:
                match = next((x for x in resolved if x.get('ref') == r['ref']), None)
                if match and match.get('verdict') != 'UNCERTAIN':
                    old_v = r['verdict']
                    r['verdict'] = _normalize_verdict(match['verdict'])
                    r['statement'] = _fix_en54_hallucination(match.get('statement', r['statement']))
                    counts[old_v] = counts.get(old_v, 0) - 1
                    counts[r['verdict']] = counts.get(r['verdict'], 0) + 1

    # ===== STORE RESULTS =====
    for r in all_results:
        pg_db.execute(
            'INSERT INTO verdict_records (verdict_id, run_id, project_id, organisation_id, '
            'paragraph_id, atom_id, verdict, statement, confidence, evidence, scope_decision, review_status) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s)',
            (str(uuid.uuid4()), run_id, project_id, org_id,
             r['paragraph_id'], None,
             r['verdict'], r['statement'], 0.85 if r['verdict'] != 'UNCERTAIN' else 0.3,
             json.dumps([{'simplex_part': r.get('simplex_part', '')}]) if r.get('simplex_part') else '[]',
             '{}',
             'flagged' if r['verdict'] in ('UNCERTAIN', 'NOT_COMPLY') else 'pending'),
        )

    # Update run
    total = sum(counts.values())
    pg_db.execute(
        'UPDATE verdict_runs SET status=%s, total_atoms=%s, comply_count=%s, partial_count=%s, '
        'not_comply_count=%s, by_others_count=%s, insufficient_count=%s, not_applicable_count=%s, '
        'completed_at=NOW() WHERE run_id=%s',
        ('completed', total, counts.get('COMPLY', 0), counts.get('PARTIAL', 0),
         counts.get('NOT_COMPLY', 0), counts.get('BY_OTHERS', 0),
         counts.get('UNCERTAIN', 0),
         counts.get('HEADING', 0) + counts.get('NOTED', 0) + counts.get('NOT_IN_OFFER', 0),
         run_id),
    )

    logger.info('Grok compliance v2 complete: %d paragraphs -> %s', total, dict(counts))
    return {'run_id': run_id, 'project_id': project_id, 'scope_of_work': scope,
            'total_paragraphs': total, 'model': GROK_MODEL, **dict(counts)}


def _gather_kb_evidence(pg_db, org_id: str, boq_parts: set) -> str:
    """Gather KB evidence from PostgreSQL for the BOQ parts."""
    evidence_lines = []

    # 1. Product facts for BOQ parts
    if boq_parts:
        placeholders = ','.join(['%s'] * len(boq_parts))
        facts = pg_db.query(
            f'SELECT part_number, fact_type, fact_key, fact_value FROM product_facts '
            f'WHERE part_number IN ({placeholders}) AND organisation_id = %s '
            f'ORDER BY part_number, fact_type',
            (*boq_parts, org_id),
        )
        for f in facts:
            evidence_lines.append(f'{f["part_number"]}: {f["fact_key"]}={f["fact_value"]}')

    # 2. Electrical data for BOQ parts
    if boq_parts:
        placeholders = ','.join(['%s'] * len(boq_parts))
        elec = pg_db.query(
            f'SELECT part_number, standby_current_ma, alarm_current_ma FROM device_electrical '
            f'WHERE part_number IN ({placeholders}) AND organisation_id = %s',
            (*boq_parts, org_id),
        )
        for e in elec:
            s = f'{e["standby_current_ma"]}mA' if e['standby_current_ma'] else '-'
            a = f'{e["alarm_current_ma"]}mA' if e['alarm_current_ma'] else '-'
            evidence_lines.append(f'{e["part_number"]}: standby={s}, alarm={a}')

    # 3. Standards from KB
    standards = pg_db.query(
        "SELECT DISTINCT part_number, fact_value FROM product_facts "
        "WHERE fact_key = 'standard' AND organisation_id = %s LIMIT 50",
        (org_id,),
    )
    for s in standards:
        evidence_lines.append(f'{s["part_number"]}: listed to {s["fact_value"]}')

    # 4. Part-to-datasheet mappings
    ds_maps = pg_db.query(
        "SELECT part_number, fact_value FROM product_facts "
        "WHERE fact_key = 'primary_datasheet' AND organisation_id = %s LIMIT 50",
        (org_id,),
    )
    for d in ds_maps:
        evidence_lines.append(f'{d["part_number"]}: datasheet={d["fact_value"]}')

    return '\n'.join(evidence_lines[:200])  # Cap at 200 lines


def _match_kb_to_batch(full_kb: str, batch_texts: list[str]) -> str:
    """Filter KB evidence to lines relevant to this batch of paragraphs."""
    batch_lower = ' '.join(t.lower() for t in batch_texts)
    relevant = []
    for line in full_kb.split('\n'):
        # Include if any keyword from the KB line appears in batch text
        parts = line.split(':')[0].strip().lower() if ':' in line else ''
        if parts and (parts in batch_lower or any(kw in batch_lower for kw in line.lower().split('=')[:1])):
            relevant.append(line)
    return '\n'.join(relevant[:50]) if relevant else full_kb[:1000]


def _requery_uncertain(uncertain: list, boq_text: str, kb_evidence: str,
                        grok_key: str, panel: str, protocol: str, scope: str) -> list:
    """Pass 2: Re-query uncertain items with full context."""
    items_text = '\n'.join(f'- [{u["ref"]}] {u["statement"]}: {u["paragraph_text"][:200]}' for u in uncertain[:30])

    prompt = f"""## RE-EVALUATION OF UNCERTAIN ITEMS

The following items were marked UNCERTAIN in Pass 1. Re-evaluate with COMPLETE data.

Panel: {panel}, Protocol: {protocol}, Scope: {scope}

## UNCERTAIN ITEMS:
{items_text}

## COMPLETE SIMPLEX BOQ (all unique parts with synonym expansions):
{boq_text[:8000]}

## KB EVIDENCE:
{kb_evidence[:3000]}

{TERMINOLOGY_REFERENCE}

## CRITICAL REMINDERS:
- "ASD" or "VEP" = Aspirating Smoke Detector = Air Sampling System. Do NOT say "not offered" if ASD/VEP is in BOQ.
- "Horn Flasher" = combined audible + visible device. It satisfies BOTH audible AND visible/visual alarm requirements.
- "Speaker Flasher" = combined voice + visible device. Speaker Flashers ARE voice evacuation + visual notification.
- "Strobe" = "Flasher" = "Beacon" = visible notification appliance.
- 4100ES panel INCLUDES fire fighters telephone, voice evacuation amplifiers, master microphone/telephone.
- Check "Also known as" and "Industry meaning" fields — they list all equivalent names.
- NEVER mark "Not Comply" due to terminology mismatch — use "UNCERTAIN" with a QUESTION instead.

## INSTRUCTIONS:
1. For each UNCERTAIN item, re-read the BOQ using ALL alternate terminology for the required device
2. If you can NOW determine compliance, update verdict with specific part number
3. If STILL uncertain, keep as UNCERTAIN with a specific QUESTION: [what you need to know]
4. Return JSON array: [{{"ref":"...", "verdict":"...", "statement":"..."}}]"""

    try:
        content = call_grok(prompt, grok_key, max_tokens=4000)
        return _parse_grok_response(content)
    except Exception as exc:
        logger.warning('Re-query failed: %s', exc)
        return []


def _parse_grok_response(content: str) -> list:
    """Parse Grok response, handling various formats."""
    try:
        json_match = re.search(r'\[.*\]', content, re.DOTALL)
        if json_match:
            return json.loads(json_match.group())
        return json.loads(content)
    except json.JSONDecodeError:
        # Try line-by-line parsing
        results = []
        for line in content.split('\n'):
            m = re.match(r'^\[?\d+\]?\s*[.:-]\s*\*?\*?(\w+)\*?\*?\s*[.:-]\s*(.*)', line.strip())
            if m:
                results.append({'ref': '', 'verdict': m.group(1), 'statement': m.group(2)})
        return results


def _normalize_verdict(verdict: str) -> str:
    """Normalize verdict to standard values."""
    v = verdict.upper().strip()
    mapping = {
        'COMPLY': 'COMPLY', 'COMPLIANT': 'COMPLY', 'COMPLIES': 'COMPLY',
        'PARTIAL': 'PARTIAL', 'PARTIAL_CONDITIONAL': 'PARTIAL',
        'NOT COMPLY': 'NOT_COMPLY', 'NOT_COMPLY': 'NOT_COMPLY', 'NON-COMPLIANT': 'NOT_COMPLY',
        'BY_OTHERS': 'BY_OTHERS', 'BY OTHERS': 'BY_OTHERS', 'N/A': 'BY_OTHERS',
        'NOT_IN_OFFER': 'NOT_IN_OFFER', 'NOT IN OFFER': 'NOT_IN_OFFER',
        'NOTED': 'NOTED', 'NOTE': 'NOTED',
        'HEADING': 'HEADING',
        'UNCERTAIN': 'UNCERTAIN', 'NEEDS_REVIEW': 'UNCERTAIN',
        'REFER_TO_DATASHEET': 'UNCERTAIN',
    }
    return mapping.get(v, 'UNCERTAIN')


def _fix_en54_hallucination(statement: str) -> str:
    """Fix false BS EN 54 compliance claims."""
    if re.search(r'comply with (BS EN 54|EN 54)', statement, re.I):
        if 'not separately' not in statement.lower() and 'not certified' not in statement.lower():
            statement = re.sub(
                r'comply with (BS EN 54[-\d]*|EN 54[-\d]*)',
                r'are UL Listed. Not separately certified to \1',
                statement, flags=re.I)
    return statement


# ============================================================
# Excel Generation
# ============================================================

def _is_noise_paragraph(text: str, ref: str) -> bool:
    """Detect noise paragraphs that should be filtered from Excel output.

    Filters: TOC entries (with "...N"), page headers/footers, document markers,
    table fragments, and date-only lines.
    """
    if not text:
        return True
    stripped = text.strip()
    if len(stripped) < 5:
        return True
    # TOC entries: "1.01 SECTION INCLUDES...2", "2.01 FIRE ALARM SYSTEM...5"
    if re.search(r'\.\.\.\s*\d+\s*$', stripped):
        return True
    # Page headers: "Rev 00 28 0003 Page 1 of 29 Dated: 17 March 2025"
    if re.match(r'^Rev\s+\d+', stripped):
        return True
    # Date-only lines
    if re.match(r'^Dated:\s+\d+', stripped):
        return True
    # "Page N of M"
    if re.match(r'^Page\s+\d+\s+of\s+\d+', stripped, re.I):
        return True
    # Document number markers: "3032-Ckr-Spc-Mep-00001"
    if re.match(r'^\d{4}-[A-Za-z]+-[A-Za-z]+-[A-Za-z]+-\d+', stripped):
        return True
    # "End Of Section..." lines
    if re.match(r'^End\s+Of\s+Section', stripped, re.I):
        return True
    # Markdown table fragments: lines starting with "|"
    if stripped.startswith('|'):
        return True
    # Section headings from markdown: "# Section 28 0003"
    if re.match(r'^#+\s+', stripped):
        return True
    # Pure "DIVISION 28..." preamble titles (not spec content)
    if re.match(r'^DIVISION\s+\d+', stripped):
        return True
    return False


def _classify_hierarchy(ref: str, text: str) -> dict:
    """Classify a paragraph into the 4-level hierarchy based on its ref.

    Returns dict with keys: level ('section'|'para'|'sub_para'|'sub_sub_para'|'text'),
    and value (the ref identifier like '1.01', 'A', '1', 'a').
    """
    if not ref:
        return {'level': 'text', 'value': None}
    ref = ref.strip()
    # Section: "1.01", "2.03" etc
    if re.match(r'^\d+\.\d+$', ref):
        return {'level': 'section', 'value': ref}
    # Letter para: "A.", "B." etc
    if re.match(r'^([A-Z])\.$', ref):
        return {'level': 'para', 'value': ref[0]}
    # Numbered sub-item: "1.", "2." etc
    if re.match(r'^(\d+)\.$', ref):
        return {'level': 'sub_para', 'value': ref[:-1]}
    # Lower-case letter: "a.", "b." etc
    if re.match(r'^([a-z])\.$', ref):
        return {'level': 'sub_sub_para', 'value': ref[0]}
    return {'level': 'text', 'value': None}


def generate_compliance_excel_from_db(pg_db, project_id: str, org_id: str) -> str | None:
    """Generate 7-column hierarchical Excel compliance statement from stored verdict_records.

    Output columns match the standard spec compliance format:
    Section | Para | Sub-Para | Sub-Sub-Para | Specification Requirement | Comply/Not Comply/Partial | Comments/Remarks
    """
    run = pg_db.query_one(
        'SELECT run_id, scope_of_work FROM verdict_runs WHERE project_id = %s ORDER BY created_at DESC LIMIT 1',
        (project_id,),
    )
    if not run:
        return None

    project = pg_db.query_one('SELECT name, locked_panel_family, locked_protocol FROM projects WHERE project_id = %s', (project_id,))

    verdicts = pg_db.query(
        'SELECT vr.verdict, vr.statement, vr.reviewer_verdict, vr.reviewer_note, '
        'sp.paragraph_ref, sp.text AS paragraph_text '
        'FROM verdict_records vr '
        'JOIN spec_paragraphs sp ON sp.paragraph_id = vr.paragraph_id '
        'WHERE vr.run_id = %s ORDER BY sp.sort_key',
        (str(run['run_id']),),
    )
    if not verdicts:
        return None

    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side

    wb = Workbook()
    ws = wb.active
    ws.title = 'Spec Compliance Matrix'
    thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
    wrap = Alignment(wrap_text=True, vertical='top')
    center_wrap = Alignment(horizontal='center', vertical='top', wrap_text=True)

    fills = {
        'COMPLY': PatternFill(start_color='D1FAE5', end_color='D1FAE5', fill_type='solid'),
        'PARTIAL': PatternFill(start_color='DBEAFE', end_color='DBEAFE', fill_type='solid'),
        'BY_OTHERS': PatternFill(start_color='F3F4F6', end_color='F3F4F6', fill_type='solid'),
        'NOTED': PatternFill(start_color='E0E7FF', end_color='E0E7FF', fill_type='solid'),
        'NOT_IN_OFFER': PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid'),
        'HEADING': PatternFill(start_color='CBD5E1', end_color='CBD5E1', fill_type='solid'),
        'UNCERTAIN': PatternFill(start_color='FDE68A', end_color='FDE68A', fill_type='solid'),
        'NOT_COMPLY': PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid'),
    }

    name = project['name'] if project else ''
    panel = project['locked_panel_family'] if project else ''
    protocol = project['locked_protocol'] if project else ''

    # Title row
    ws.merge_cells('A1:G1')
    ws['A1'] = f'SPECIFICATION COMPLIANCE STATEMENT — {name}'
    ws['A1'].font = Font(bold=True, size=14, color='1A365D')
    ws.merge_cells('A2:G2')
    ws['A2'] = f'Panel: {panel or "-"} | Protocol: {protocol or "-"} | Scope: {run["scope_of_work"]}'

    # Filter out noise and count verdicts
    clean_verdicts = [v for v in verdicts if not _is_noise_paragraph(v['paragraph_text'] or '', v['paragraph_ref'] or '')]
    counts = Counter(v['reviewer_verdict'] or v['verdict'] for v in clean_verdicts)
    ws.merge_cells('A3:G3')
    ws['A3'] = (f'Comply: {counts.get("COMPLY",0)} | Partial: {counts.get("PARTIAL",0)} | '
                f'Not Comply: {counts.get("NOT_COMPLY",0)} | By Others: {counts.get("BY_OTHERS",0)} | '
                f'Not In Offer: {counts.get("NOT_IN_OFFER",0)} | Uncertain: {counts.get("UNCERTAIN",0)}')

    # Column headers (7 columns matching sample hierarchy format)
    hdr_font = Font(bold=True, size=10, color='FFFFFF')
    hdr_fill = PatternFill(start_color='1A365D', end_color='1A365D', fill_type='solid')
    headers = ['Section', 'Para', 'Sub-Para', 'Sub-Sub-Para',
               'Specification Requirement', 'Comply / Not Comply / Partial', 'Comments / Remarks']
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=5, column=col, value=h)
        c.font = hdr_font
        c.fill = hdr_fill
        c.border = thin
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    ws.column_dimensions['A'].width = 10
    ws.column_dimensions['B'].width = 8
    ws.column_dimensions['C'].width = 10
    ws.column_dimensions['D'].width = 12
    ws.column_dimensions['E'].width = 75
    ws.column_dimensions['F'].width = 22
    ws.column_dimensions['G'].width = 55

    # Track current hierarchy context
    current_section = ''
    current_para = ''
    current_sub_para = ''

    row = 6
    for v in clean_verdicts:
        verdict = v['reviewer_verdict'] or v['verdict']
        statement = v['reviewer_note'] or v['statement']
        is_heading = verdict == 'HEADING'
        fill = fills.get(verdict, PatternFill())
        ref = (v['paragraph_ref'] or '').strip()
        text = (v['paragraph_text'] or '').strip()

        # Classify hierarchy level
        hier = _classify_hierarchy(ref, text)

        # Determine column values based on hierarchy
        sec_val = ''
        para_val = ''
        sub_para_val = ''
        sub_sub_para_val = ''

        if hier['level'] == 'section':
            current_section = hier['value']
            current_para = ''
            current_sub_para = ''
            sec_val = current_section
            # For section headings, strip the section number prefix from text
            text = re.sub(r'^\d+\.\d+\s*', '', text).strip()
        elif hier['level'] == 'para':
            sec_val = current_section
            current_para = hier['value']
            current_sub_para = ''
            para_val = current_para
            # Strip the letter prefix from text
            text = re.sub(r'^[A-Z]\.\s*', '', text).strip()
        elif hier['level'] == 'sub_para':
            sec_val = current_section
            para_val = current_para
            current_sub_para = hier['value']
            sub_para_val = current_sub_para
            # Strip the number prefix from text
            text = re.sub(r'^\d+\.\s*', '', text).strip()
        elif hier['level'] == 'sub_sub_para':
            sec_val = current_section
            para_val = current_para
            sub_sub_para_val = hier['value']
            # Strip the letter prefix from text
            text = re.sub(r'^[a-z]\.\s*', '', text).strip()
        else:
            # Unclassified text — keep under current section context
            sec_val = current_section

        # Write cells
        for col in range(1, 8):
            ws.cell(row=row, column=col).border = thin

        ws.cell(row=row, column=1, value=sec_val)
        ws.cell(row=row, column=2, value=para_val)
        ws.cell(row=row, column=3, value=sub_para_val)
        ws.cell(row=row, column=4, value=sub_sub_para_val)

        tc = ws.cell(row=row, column=5, value=text)
        tc.alignment = wrap

        if is_heading:
            # Section heading row: bold, shaded, no verdict
            tc.font = Font(bold=True, size=10, color='1A365D')
            for col in range(1, 8):
                ws.cell(row=row, column=col).fill = fills['HEADING']
            ws.cell(row=row, column=6, value='—')
            ws.cell(row=row, column=7, value='')
        else:
            # Content row with verdict
            vc = ws.cell(row=row, column=6, value=verdict)
            vc.fill = fill
            vc.font = Font(bold=True, size=9)
            vc.alignment = center_wrap
            sc = ws.cell(row=row, column=7, value=statement)
            sc.alignment = wrap
            sc.fill = fill

        lines = max(2, len(text) // 85 + 1)
        ws.row_dimensions[row].height = min(200, lines * 15)
        row += 1

    ws.freeze_panes = 'A6'
    ws.auto_filter.ref = f'A5:G{row-1}'

    tmp = tempfile.mktemp(suffix='.xlsx')
    wb.save(tmp)
    return tmp
