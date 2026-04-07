from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from .db import Database
from .models import QBOQItem
from .util import new_id, json_dumps

PART_RE = re.compile(r'\b(?:\d{4}-\d{4}|\d{4}ES|[A-Z0-9]{2,8}ES)\b')


def load_qboq(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if p.suffix.lower() == '.json':
        data = json.loads(p.read_text(encoding='utf-8'))
        return data['items'] if isinstance(data, dict) and 'items' in data else data
    if p.suffix.lower() in {'.xlsx', '.xlsm', '.xltx', '.xltm'}:
        return _load_excel_rows(p)
    if p.suffix.lower() in {'.csv', '.tsv'}:
        delimiter = '\t' if p.suffix.lower() == '.tsv' else ','
        with p.open('r', encoding='utf-8', newline='') as f:
            return list(csv.DictReader(f, delimiter=delimiter))
    text = p.read_text(encoding='utf-8')
    return _parse_markdown_table(text)


def ingest_qboq(db: Database, project_id: str, path: str | Path) -> list[str]:
    items = load_qboq(path)
    ids: list[str] = []
    for idx, raw in enumerate(items, start=1):
        desc = str(raw.get('description') or raw.get('Material') or raw.get('Description') or raw.get('item') or '')
        parts = PART_RE.findall(f"{raw.get('part_number', '')} {desc} {raw.get('Product ID', '')} {raw.get('Designation', '')}")
        primary = parts[0] if parts else str(raw.get('part_number') or raw.get('Designation') or raw.get('Product ID') or f'ITEM-{idx}')
        inference_text = ' '.join(str(x) for x in [primary, desc, raw.get('Product ID', ''), raw.get('Designation', '')] if x)
        meta = {'extra_part_numbers': parts[1:], 'source_row': raw}
        record = QBOQItem(
            id=new_id('qboq'),
            project_id=project_id,
            line_no=int(float(raw.get('line_no') or raw.get('S. No') or raw.get('Sr. No.') or idx)),
            part_number=primary,
            description=desc,
            qty=float(raw.get('qty') or raw.get('Qty') or raw.get('Quantity') or 1),
            uom=raw.get('uom') or raw.get('Unit'),
            unit_price=_to_float(raw.get('unit_price') or raw.get('Unit Price')),
            total_price=_to_float(raw.get('total_price') or raw.get('Total Price')),
            protocol_family=(raw.get('protocol_family') or _infer_protocol(inference_text)),
            panel_family=(raw.get('panel_family') or _infer_panel(inference_text)),
            device_class=(raw.get('device_class') or _infer_device_class(inference_text)),
            selected_role=raw.get('selected_role') or _infer_role(inference_text),
            host_panel_family=raw.get('host_panel_family') or _infer_host_panel(inference_text),
            metadata_json=json_dumps(meta),
        )
        db.insert_record('qboq_items', record)
        ids.append(record.id)
    return ids


def _infer_protocol(desc: str) -> str | None:
    lowered = desc.lower()
    if 'idnet' in lowered:
        return 'IDNET'
    if 'idnac' in lowered:
        return 'IDNAC'
    if ' mx ' in f' {lowered} ' or lowered.startswith('mx ') or 'mx pull station' in lowered or 'mx relay' in lowered or 'mx mini' in lowered:
        return 'MX'
    return None


def _infer_panel(desc: str) -> str | None:
    for panel in ['4100ES', '4010ES', '4007ES']:
        if panel.lower() in desc.lower():
            return panel
    return None


def _infer_host_panel(desc: str) -> str | None:
    m = re.search(r'for\s+(4100ES|4010ES|4007ES)', desc, re.I)
    return m.group(1).upper() if m else None


def _infer_role(desc: str) -> str | None:
    lowered = desc.lower()
    if 'main fire alarm control panel' in lowered or 'master' in lowered:
        return 'MASTER_PANEL'
    if 'sub fire alarm control panel' in lowered or 'sub panel' in lowered:
        return 'SUB_PANEL'
    return None


def _infer_device_class(desc: str) -> str | None:
    lowered = desc.lower()
    if 'panel' in lowered:
        return 'panel'
    if 'repeater' in lowered or 'annunciator' in lowered:
        return 'annunciator'
    if 'detector base' in lowered or 'base for detector' in lowered or 'isolator base' in lowered:
        return 'base'
    if 'detector' in lowered:
        return 'detector'
    if 'pull station' in lowered or 'manual call point' in lowered:
        return 'manual_station'
    if 'module' in lowered or 'iam' in lowered or 'ifu' in lowered or 'relay' in lowered or 'monitor' in lowered:
        return 'module'
    if 'speaker' in lowered or 'horn' in lowered or 'strobe' in lowered or 'flasher' in lowered:
        return 'notification'
    if 'telephone' in lowered or 'phone' in lowered:
        return 'telephone'
    if 'bacnet' in lowered or 'network card' in lowered or 'loop card' in lowered or 'rs 232' in lowered:
        return 'internal_module'
    return None


def _to_float(value):
    if value in (None, ''):
        return None
    try:
        return float(str(value).replace(',', ''))
    except Exception:
        return None


def _parse_markdown_table(text: str) -> list[dict[str, Any]]:
    lines = [ln.strip() for ln in text.splitlines() if '|' in ln]
    if len(lines) < 2:
        return []
    headers = [c.strip() for c in lines[0].strip('|').split('|')]
    rows = []
    for line in lines[1:]:
        if re.match(r'^\|?\s*[:-]+', line):
            continue
        cells = [c.strip() for c in line.strip('|').split('|')]
        rows.append({headers[i] if i < len(headers) else f'col_{i+1}': cells[i] for i in range(len(cells))})
    return rows


def _load_excel_rows(path: Path) -> list[dict[str, Any]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError('openpyxl is required to read .xlsx BOQ/QBOQ files') from exc

    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        for sheet in workbook.worksheets:
            rows = list(sheet.iter_rows(values_only=True))
            parsed = _sheet_rows_to_dicts(rows)
            if parsed:
                return parsed
    finally:
        workbook.close()
    return []


def _sheet_rows_to_dicts(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    header_idx = None
    headers: list[str] = []
    for idx, row in enumerate(rows):
        values = [str(cell).strip() if cell is not None else '' for cell in row]
        if _looks_like_qboq_header(values):
            header_idx = idx
            headers = [val or f'col_{col+1}' for col, val in enumerate(values)]
            break
    if header_idx is None:
        return []

    items: list[dict[str, Any]] = []
    for row in rows[header_idx + 1:]:
        values = [cell if cell is not None else '' for cell in row]
        if not any(str(cell).strip() for cell in values):
            continue
        item = {headers[col] if col < len(headers) else f'col_{col+1}': values[col] for col in range(len(values))}
        if any(str(v).strip() for v in item.values()):
            items.append(item)
    return items


def _looks_like_qboq_header(values: list[str]) -> bool:
    lowered = [v.lower() for v in values if v]
    if not lowered:
        return False
    hits = 0
    for token in ('description', 'qty', 'quantity', 'part', 'product id', 'designation', 'unit', 'unit price', 'total price'):
        if any(token in value for value in lowered):
            hits += 1
    return hits >= 2
