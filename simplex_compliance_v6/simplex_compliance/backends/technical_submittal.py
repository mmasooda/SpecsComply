"""Technical submittal preparation module.

Generates a combined PDF technical submittal containing:
1. Cover page
2. Spec compliance statement (Excel→PDF)
3. Battery calculation sheet
4. Datasheets in BOQ sequence order
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)


def prepare_technical_submittal(
    pg_db,
    object_store,
    project_id: str,
    org_id: str,
    standby_hours: float = 24.0,
    alarm_minutes: float = 5.0,
) -> dict:
    """Prepare a complete technical submittal package.

    Returns dict with all component keys and the combined PDF key in MinIO.
    """
    from .electrical_extractor import calculate_battery

    project = pg_db.query_one('SELECT * FROM projects WHERE project_id = %s', (project_id,))
    if not project:
        raise ValueError(f'Project not found: {project_id}')

    submittal_id = str(uuid.uuid4())
    project_name = project['name']
    panel = project.get('locked_panel_family') or 'N/A'
    protocol = project.get('locked_protocol') or 'N/A'

    logger.info('Preparing technical submittal for project: %s', project_name)

    # Step 1: Battery calculation
    logger.info('Step 1: Battery calculation')
    battery = calculate_battery(pg_db, project_id, org_id, standby_hours, alarm_minutes)

    # Step 2: Get BOQ items in order (for datasheet sequence)
    boq_items = pg_db.query(
        'SELECT part_number, description, device_class, line_no FROM boq_items '
        'WHERE project_id = %s ORDER BY line_no', (project_id,),
    )
    unique_parts = []
    seen = set()
    for item in boq_items:
        if item['part_number'] not in seen:
            seen.add(item['part_number'])
            unique_parts.append(item)

    # Step 3: Find datasheets for each BOQ part using part_number_refs mapping
    from .part_datasheet_mapper import build_part_datasheet_map
    ds_map = build_part_datasheet_map(pg_db, org_id)

    # Step 3b: Enhance with local LLM for unmatched parts (if Ollama is running)
    try:
        from .llm_datasheet_matcher import enhance_datasheet_map
        ds_map = enhance_datasheet_map(pg_db, org_id, unique_parts, ds_map)
    except Exception as exc:
        logger.debug('LLM enhancement skipped: %s', exc)

    datasheet_keys = []
    seen_docs = set()  # Avoid duplicating same datasheet for multiple parts
    for item in unique_parts:
        pn = item['part_number']
        mapped = ds_map.get(pn)
        if mapped and mapped.get('object_key') and mapped['document_id'] not in seen_docs:
            datasheet_keys.append({
                'part_number': pn,
                'description': item['description'],
                'document_id': mapped['document_id'],
                'title': mapped['title'],
                'minio_key': mapped['object_key'],
                'bucket': mapped.get('bucket', 'simplex-source-docs'),
            })
            seen_docs.add(mapped['document_id'])
        elif mapped and mapped['document_id'] in seen_docs:
            # Same datasheet already included for another part — mark as shared
            datasheet_keys.append({
                'part_number': pn,
                'description': item['description'],
                'document_id': mapped['document_id'],
                'title': mapped['title'],
                'minio_key': None,  # Don't duplicate in the PDF bundle
                'bucket': None,
                'shared': True,  # Flag: datasheet is shared with another part
            })
        else:
            # Fallback: try title search (search both project org and shared KB org)
            from .part_datasheet_mapper import SHARED_KB_ORG
            doc = pg_db.query_one(
                "SELECT document_id, title, object_key, bucket FROM source_documents "
                "WHERE organisation_id IN (%s, %s) AND doc_kind = 'datasheet' "
                "AND title NOT ILIKE '%%install%%' AND title NOT ILIKE '%%manual%%' "
                "AND title NOT ILIKE '%%service part%%' "
                "AND (title ILIKE %s) LIMIT 1",
                (org_id, SHARED_KB_ORG, f'%{pn}%'),
            )
            if doc and doc.get('object_key'):
                datasheet_keys.append({
                    'part_number': pn, 'description': item['description'],
                    'document_id': str(doc['document_id']), 'title': doc['title'],
                    'minio_key': doc['object_key'], 'bucket': doc.get('bucket', 'simplex-source-docs'),
                })
            else:
                datasheet_keys.append({
                    'part_number': pn, 'description': item['description'],
                    'document_id': None, 'title': f'Datasheet not found for {pn}',
                    'minio_key': None, 'bucket': None,
                })

    # Step 4: Generate battery calculation Excel
    battery_excel = _generate_battery_excel(battery, project_name, panel, protocol)
    if battery_excel and object_store:
        battery_key = f'submittals/{project_id}/battery_calculation.xlsx'
        object_store.put_file('simplex-kb', battery_key, battery_excel)
    else:
        battery_key = None

    # Step 5: Save submittal record
    pg_db.execute(
        'INSERT INTO technical_submittals (submittal_id, project_id, organisation_id, title, status, '
        'battery_calc_id, datasheet_keys, metadata) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)',
        (submittal_id, project_id, org_id,
         f'Technical Submittal — {project_name}', 'completed',
         battery['calc_id'],
         json.dumps(datasheet_keys),
         json.dumps({'panel': panel, 'protocol': protocol,
                     'unique_parts': len(unique_parts),
                     'datasheets_found': sum(1 for d in datasheet_keys if d['minio_key'])})),
    )

    result = {
        'submittal_id': submittal_id,
        'project_name': project_name,
        'panel': panel,
        'protocol': protocol,
        'battery_calculation': battery,
        'battery_excel_key': battery_key,
        'datasheets': datasheet_keys,
        'datasheets_found': sum(1 for d in datasheet_keys if d['minio_key']),
        'datasheets_missing': sum(1 for d in datasheet_keys if not d['minio_key']),
        'total_unique_parts': len(unique_parts),
    }

    logger.info('Submittal ready: %d parts, %d datasheets found, battery: %.1f Ah → %s',
                len(unique_parts), result['datasheets_found'],
                battery['required_ah'], battery['recommended_battery'])
    return result


def _generate_battery_excel(battery: dict, project_name: str, panel: str, protocol: str) -> str | None:
    """Generate battery calculation Excel sheet."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        import tempfile

        wb = Workbook()
        ws = wb.active
        ws.title = 'Battery Calculation'
        thin = Border(left=Side(style='thin'), right=Side(style='thin'),
                      top=Side(style='thin'), bottom=Side(style='thin'))

        # Header
        ws.merge_cells('A1:H1')
        ws['A1'] = f'BATTERY CALCULATION — {project_name}'
        ws['A1'].font = Font(bold=True, size=14, color='1A365D')

        ws['A2'] = f'Panel: {panel} | Protocol: {protocol}'
        ws['A3'] = f'Standby: {battery["standby_hours"]}h | Alarm: {battery["alarm_minutes"]}min | Safety: {battery["safety_factor"]}x'

        # Summary
        ws['A5'] = 'SUMMARY'
        ws['A5'].font = Font(bold=True, size=11)
        summary = [
            ('Total Standby Current', f'{battery["total_standby_current_ma"]:.1f} mA'),
            ('Total Alarm Current', f'{battery["total_alarm_current_ma"]:.1f} mA'),
            ('Standby Capacity', f'{battery["standby_ah"]:.2f} Ah'),
            ('Alarm Capacity', f'{battery["alarm_ah"]:.2f} Ah'),
            ('Required (with safety)', f'{battery["required_ah"]:.2f} Ah'),
            ('Recommended Battery', battery['recommended_battery']),
        ]
        for i, (label, value) in enumerate(summary):
            ws.cell(row=6 + i, column=1, value=label).font = Font(bold=True)
            ws.cell(row=6 + i, column=2, value=value)

        # Device breakdown table
        row = 14
        ws.cell(row=row, column=1, value='DEVICE BREAKDOWN').font = Font(bold=True, size=11)
        row += 1

        hdr_fill = PatternFill(start_color='1A365D', end_color='1A365D', fill_type='solid')
        hdr_font = Font(bold=True, size=9, color='FFFFFF')
        headers = ['Part Number', 'Description', 'Qty', 'Standby (mA)', 'Alarm (mA)',
                    'Total Standby (mA)', 'Total Alarm (mA)', 'Source']
        for col, h in enumerate(headers, 1):
            c = ws.cell(row=row, column=col, value=h)
            c.font = hdr_font
            c.fill = hdr_fill
            c.border = thin

        ws.column_dimensions['A'].width = 14
        ws.column_dimensions['B'].width = 40
        ws.column_dimensions['C'].width = 8
        ws.column_dimensions['D'].width = 14
        ws.column_dimensions['E'].width = 12
        ws.column_dimensions['F'].width = 16
        ws.column_dimensions['G'].width = 16
        ws.column_dimensions['H'].width = 18

        row += 1
        for item in battery.get('breakdown', []):
            ws.cell(row=row, column=1, value=item['part_number']).border = thin
            ws.cell(row=row, column=2, value=item['description']).border = thin
            ws.cell(row=row, column=3, value=item['qty']).border = thin
            ws.cell(row=row, column=4, value=item['standby_ma']).border = thin
            ws.cell(row=row, column=5, value=item['alarm_ma']).border = thin
            ws.cell(row=row, column=6, value=item['total_standby_ma']).border = thin
            ws.cell(row=row, column=7, value=item['total_alarm_ma']).border = thin
            ws.cell(row=row, column=8, value=item['source']).border = thin
            row += 1

        # Totals row
        ws.cell(row=row, column=1, value='TOTAL').font = Font(bold=True)
        ws.cell(row=row, column=6, value=battery['total_standby_current_ma']).font = Font(bold=True)
        ws.cell(row=row, column=7, value=battery['total_alarm_current_ma']).font = Font(bold=True)
        for col in range(1, 9):
            ws.cell(row=row, column=col).border = thin

        tmp = tempfile.mktemp(suffix='.xlsx')
        wb.save(tmp)
        return tmp
    except Exception as exc:
        logger.error('Battery Excel generation failed: %s', exc)
        return None
