"""BOQ/QBOQ PDF import: Extract part numbers, quantities, descriptions from quotation PDFs.

Enterprise-grade parser: reads EVERY row of BOQ tables regardless of manufacturer
or part number format (Simplex, Notifier, EST, Hochiki, etc.).

Pipeline: PDF → Mistral OCR → parse markdown tables → extract ALL line items → store.
"""
from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

# ============================================================
# Part Number Patterns — comprehensive, manufacturer-agnostic
# ============================================================
# Tier 1: Standard Simplex NNNN-NNNN (e.g., 4098-5265, 2084-9001)
_RE_SIMPLEX_STD = re.compile(r'\b\d{4}-\d{3,4}\b')
# Tier 2: Panel families with suffix letters (4100ES, 4010ES, 4007ES)
_RE_PANEL_FAMILY = re.compile(r'\b(?:4100|4010|4007)ES\b', re.I)
# Tier 3: Alphanumeric product codes — matches ANY plausible part number:
#   49WPBB-AVVOWR, EL3RSPK, VEP, LQ 350, 4190, 6010-300, VESDA-E, FMM-1, etc.
_RE_ALPHA_PART = re.compile(
    r'\b(?:'
    r'[A-Z]{2,}[\d]+[A-Z]*'        # EL3RSPK, VEP3, FMM1
    r'|[A-Z]+\d+[A-Z]*-[A-Z0-9]+'  # 49WPBB-AVVOWR, VESDA-E-VEU
    r'|[A-Z]{2,}\s+\d+'            # LQ 350
    r'|[A-Z]{2,}'                   # VEP, VESDA (2+ uppercase letters)
    r'|\d{3,5}[A-Z]+'              # 4190ES, 4190, 6010L
    r'|\d{3,5}-\d{1,5}'            # 6010-300 (N-N but not 4-4)
    r')\b'
)
# Noise words that look like part numbers but aren't — skip these
_NOISE_WORDS = frozenset({
    'BILL', 'BOQ', 'TOTAL', 'SUB', 'QTY', 'NOS', 'PCS', 'SETS', 'LOTS',
    'USD', 'AED', 'SAR', 'QAR', 'BHD', 'OMR', 'KWD', 'EUR', 'GBP',
    'ITEM', 'SL', 'REF', 'DESC', 'UNIT', 'PRICE', 'AMOUNT', 'RATE',
    'PAGE', 'DATE', 'REV', 'OPTION', 'NOTE', 'VAT', 'TAX',
    'WP', 'IP', 'AC', 'DC', 'VA', 'HZ', 'DB', 'MM', 'CM', 'KG', 'LB',
    'LED', 'LCD', 'USB', 'LAN', 'WAN', 'CPU', 'RAM', 'ROM', 'HDD', 'SSD',
    'THE', 'AND', 'FOR', 'WITH', 'FROM', 'THIS', 'THAT', 'ALL', 'NOT',
    'SECTION', 'PART', 'TYPE', 'MODEL', 'GRADE', 'CLASS', 'ZONE',
    'FIRE', 'ALARM', 'SYSTEM', 'SMOKE', 'HEAT', 'WALL', 'CEILING',
    'MAIN', 'REMOTE', 'MANUAL', 'CALL', 'POINT', 'LOOP', 'CARD',
    'CABLE', 'WIRE', 'CONDUIT', 'PIPE', 'DUCT', 'MOUNT', 'BASE',
    'SUPPLY', 'POWER', 'BATTERY', 'CHARGER', 'PANEL', 'CONTROL',
    'MONITOR', 'MODULE', 'RELAY', 'HORN', 'STROBE', 'SPEAKER',
    'DETECTOR', 'SENSOR', 'INDICATOR', 'ISOLATOR', 'EXTENDER',
    'NETWORK', 'FIBER', 'OPTIC', 'COPPER', 'INTERFACE',
    'ADDRESSABLE', 'CONVENTIONAL', 'MULTI', 'BUILT', 'INBUILT',
    'HEAD', 'BACK', 'BOX', 'JACK', 'PHONE', 'TELEPHONE',
    'FLASHER', 'SOUNDER', 'SIREN', 'BELL', 'NOTIFICATION',
    'CO', 'IN', 'NO', 'ON', 'OF', 'AT', 'BY', 'OR', 'IF', 'TO', 'UP',
    'MX', 'SLC', 'NAC', 'IDC', 'EOL', 'IAM', 'ZAM', 'IFU',
    'EA', 'PC', 'SET', 'LOT', 'NOS', 'PCS',
    'END', 'CONT', 'CONTINUED', 'SEE', 'REFER',
    'RAWABI', 'GULF', 'MARVEL', 'LTD',
    'SIMPLEX', 'JOHNSON', 'CONTROLS', 'NOTIFIER', 'HOCHIKI', 'EST',
    'BOSCH', 'SIEMENS', 'HONEYWELL', 'TYCO', 'EDWARDS', 'GAMEWELL',
    'OPT', 'STD', 'MAX', 'MIN', 'NEW', 'OLD',
    'GRAPHICS', 'SOFTWARE', 'DELL', 'EPSON', 'PRINTER',
    'TSW', 'PCM', 'AGM', 'AMP',
})

# Known part numbers for specific non-standard products (manufacturer-specific)
# This serves as a "whitelist" for codes that would otherwise be filtered as noise.
KNOWN_NONSTANDARD_PARTS = {
    'VEP': 'Aspirating Smoke Detector (ASD) — 4 Pipe VESDA/ASD Detector with pipes and fittings',
    'EL3RSPK': 'Weatherproof Wall Mount Speaker — WP rated speaker for outdoor/wet areas',
    'LQ 350': 'Epson Printer — for fire alarm graphics workstation',
    '49WPBB-AVVOWR': 'Weatherproof Back Box for WP Horn/Strobe Flasher',
    'VESDA-E': 'VESDA-E Very Early Smoke Detection Apparatus — aspirating smoke detector',
}

# Combined pattern for legacy (backward-compatible) use
PART_RE = re.compile(
    r'\b(\d{4}-\d{3,4}|4100ES|4010ES|4007ES'
    r'|VEP|EL3RSPK|49WPBB-AVVOWR|LQ\s*350'
    r'|\d{4}(?=[^-\d]|\b))\b', re.I
)

# Quantity pattern
QTY_RE = re.compile(r'\b(\d+(?:\.\d+)?)\s*(?:nos?|pcs?|sets?|lots?|ea)?\b', re.I)
# Price pattern
PRICE_RE = re.compile(r'\b(\d{1,3}(?:,\d{3})*(?:\.\d{2})?)\b')


def import_boq_pdf(
    pg_db,
    mistral_api_key: str,
    boq_pdf_path: str | Path,
    project_id: str,
    org_id: str = '00000000-0000-0000-0000-000000000001',
) -> dict:
    """Import a BOQ/quotation PDF into boq_items table.

    Pipeline: PDF → Mistral OCR → parse tables → extract line items → store
    """
    from .kb_pipeline_pg import _mistral_ocr, sanitize_text
    from ..util import sha256_file

    boq_pdf_path = Path(boq_pdf_path)
    logger.info('Importing BOQ: %s', boq_pdf_path.name)

    # OCR the BOQ
    ocr_result = _mistral_ocr(mistral_api_key, boq_pdf_path)
    ocr_pages = ocr_result.get('pages', [])
    logger.info('BOQ OCR complete: %d pages', len(ocr_pages))

    # Insert source document
    doc_id = str(uuid.uuid4())
    content_hash = sha256_file(boq_pdf_path) if boq_pdf_path.exists() else None
    pg_db.execute(
        'INSERT INTO source_documents (document_id, organisation_id, project_id, doc_kind, title, '
        'filename, content_hash, mime_type, page_count, trust_tier, ocr_engine, '
        'source_path, status) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
        (doc_id, org_id, project_id, 'boq', boq_pdf_path.stem, boq_pdf_path.name,
         content_hash, 'application/pdf', len(ocr_pages), 'PROJECT',
         'mistral', str(boq_pdf_path), 'extracted'),
    )

    # Parse all pages for BOQ table rows
    combined_md = '\n\n'.join(sanitize_text(p.get('markdown', '')) for p in ocr_pages)
    line_items = _extract_boq_lines(combined_md)

    # Insert line items
    for item in line_items:
        item_id = str(uuid.uuid4())
        pg_db.execute(
            'INSERT INTO boq_items (item_id, project_id, organisation_id, line_no, '
            'part_number, description, qty, uom, unit_price, total_price, '
            'device_class, source_document_id) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (item_id, project_id, org_id, item['line_no'],
             item['part_number'], item['description'], item['qty'],
             item.get('uom'), item.get('unit_price'), item.get('total_price'),
             item.get('device_class'), doc_id),
        )

    # Infer protocol and panel family from BOQ parts and full text
    protocol = _infer_protocol(line_items)
    panel_family = _infer_panel_family(line_items, combined_md)
    if protocol or panel_family:
        updates = []
        params = []
        if protocol:
            updates.append('locked_protocol = %s')
            params.append(protocol)
        if panel_family:
            updates.append('locked_panel_family = %s')
            params.append(panel_family)
        params.append(project_id)
        pg_db.execute(f'UPDATE projects SET {", ".join(updates)} WHERE project_id = %s', tuple(params))

    result = {
        'document_id': doc_id,
        'pages': len(ocr_pages),
        'line_items': len(line_items),
        'unique_parts': len(set(item['part_number'] for item in line_items)),
        'inferred_protocol': protocol,
        'inferred_panel_family': panel_family,
    }
    logger.info('BOQ import complete: %d line items, %d unique parts, protocol=%s, panel=%s',
                len(line_items), result['unique_parts'], protocol, panel_family)
    return result


# ============================================================
# Table-structure-aware BOQ line extractor
# ============================================================

def _extract_boq_lines(markdown: str) -> list[dict]:
    """Extract BOQ line items from markdown text using table-structure parsing.

    Two-pass approach:
      Pass 1: Parse markdown tables by '|' separator — identify Part No. column
              by header detection, then extract every data row.
      Pass 2: Fall back to regex scanning for non-table lines (e.g., bullet lists,
              plain text with part numbers).

    This captures ALL part number formats from ANY manufacturer:
      - Simplex: 4098-5265, 4100ES, 2084-9001
      - Non-standard: VEP, EL3RSPK, 49WPBB-AVVOWR, LQ 350, 6010-300, 4190
      - Other manufacturers: FMM-1, VESDA-E-VEU, HM-1001, etc.
    """
    items = []
    line_no = 0
    seen_keys = set()  # Prevent duplicates from overlapping passes

    # ── Pass 1: Table-structure parsing ──
    lines = markdown.split('\n')
    part_col_idx = None  # Which column index holds the part number
    desc_col_idx = None
    qty_col_idx = None
    unit_price_col_idx = None
    total_price_col_idx = None
    in_table = False

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            # Blank line resets table context
            in_table = False
            part_col_idx = None
            continue

        # Is this a markdown table row?
        if '|' not in stripped:
            in_table = False
            part_col_idx = None
            continue

        cells = [c.strip() for c in stripped.split('|')]
        # Remove empty first/last cells from leading/trailing pipes
        if cells and cells[0] == '':
            cells = cells[1:]
        if cells and cells[-1] == '':
            cells = cells[:-1]

        if len(cells) < 3:
            continue

        # Table separator rows (e.g., |---|---|---|)
        if all(re.match(r'^[-:]+$', c) for c in cells if c):
            continue

        # ── Detect header row ──
        header_text = ' '.join(cells).lower()
        if _is_table_header(cells):
            in_table = True
            part_col_idx, desc_col_idx, qty_col_idx, unit_price_col_idx, total_price_col_idx = \
                _identify_columns(cells)
            logger.debug('Table header detected: part_col=%s desc_col=%s qty_col=%s',
                         part_col_idx, desc_col_idx, qty_col_idx)
            continue

        # ── If we haven't found a header yet, try auto-detecting columns ──
        if not in_table and part_col_idx is None:
            # Heuristic: if first cell looks like a serial number (1, 2, 3...)
            # and second cell looks like a part number, assume table format
            if _looks_like_serial(cells[0]) and len(cells) >= 4:
                candidate_part = cells[1].strip()
                if _is_valid_part_number(candidate_part):
                    in_table = True
                    part_col_idx = 1
                    desc_col_idx = 2
                    qty_col_idx = 3 if len(cells) > 3 else None
                    unit_price_col_idx = None
                    total_price_col_idx = None
                    if len(cells) >= 6:
                        unit_price_col_idx = -2
                        total_price_col_idx = -1

        if not in_table:
            # Try direct: first cell IS the part number (no serial number column)
            candidate_part = cells[0].strip()
            if _is_valid_part_number(candidate_part) and len(cells) >= 3:
                in_table = True
                part_col_idx = 0
                desc_col_idx = 1
                qty_col_idx = 2 if len(cells) > 2 else None
                unit_price_col_idx = None
                total_price_col_idx = None
                if len(cells) >= 5:
                    unit_price_col_idx = -2
                    total_price_col_idx = -1

        if not in_table:
            continue

        # ── Extract data from this table row ──
        part_number = _safe_cell(cells, part_col_idx).strip()
        if not part_number:
            continue

        # Skip sub-heading rows like "BILL 3.3 - SUITES option 1"
        if _is_subtotal_or_heading(part_number, cells):
            continue

        # Validate part number
        if not _is_valid_part_number(part_number):
            continue

        # Normalize part number (collapse internal whitespace)
        part_number = re.sub(r'\s+', ' ', part_number).strip()

        # Extract description
        desc = _safe_cell(cells, desc_col_idx).strip() if desc_col_idx is not None else ''
        if not desc:
            # Fall back: concatenate remaining text cells
            desc = ' '.join(c for i, c in enumerate(cells)
                           if i != part_col_idx and not re.match(r'^[\d,.]+$', c)).strip()
        desc = desc[:300] if desc else part_number

        # Extract quantity
        qty = 1.0
        if qty_col_idx is not None:
            qty_text = _safe_cell(cells, qty_col_idx)
            qty = _parse_qty(qty_text, part_number)

        # Extract prices
        unit_price, total_price = _extract_prices_from_cells(cells, part_col_idx, desc_col_idx, qty_col_idx)

        # Classify device
        device_class = _classify_device(desc, part_number)

        # Dedup key
        dedup_key = f'{part_number}|{desc[:50]}|{qty}'
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        line_no += 1
        items.append({
            'line_no': line_no,
            'part_number': part_number,
            'description': desc,
            'qty': qty,
            'uom': 'nos',
            'unit_price': unit_price,
            'total_price': total_price,
            'device_class': device_class,
        })

    # ── Pass 2: Regex fallback for non-table lines ──
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or '|' in stripped:
            continue  # Already handled by table parser

        # Look for any part number patterns in free text
        for regex in [_RE_SIMPLEX_STD, _RE_PANEL_FAMILY]:
            for match in regex.finditer(stripped):
                part = match.group()
                dedup_key = f'{part}|{stripped[:50]}'
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                line_no += 1
                desc = _extract_description_from_text(stripped, part)
                qty = _extract_quantity_from_text(stripped, part)
                device_class = _classify_device(desc, part)

                items.append({
                    'line_no': line_no,
                    'part_number': part,
                    'description': desc,
                    'qty': qty,
                    'uom': 'nos',
                    'unit_price': None,
                    'total_price': None,
                    'device_class': device_class,
                })

    logger.info('Extracted %d BOQ line items (%d unique parts)',
                len(items), len(set(i['part_number'] for i in items)))
    return items


def _is_table_header(cells: list[str]) -> bool:
    """Detect if a row of cells is a table header row."""
    combined = ' '.join(cells).lower()
    # Must contain at least 2 of these header keywords
    keywords = ['part', 'description', 'qty', 'quantity', 'unit', 'price',
                'total', 'amount', 'model', 'cat', 'item', 'sl', 'no',
                'rate', 'uom']
    matches = sum(1 for kw in keywords if kw in combined)
    return matches >= 2


def _identify_columns(header_cells: list[str]) -> tuple:
    """Identify column indices from header row.

    Returns: (part_col, desc_col, qty_col, unit_price_col, total_price_col)
    """
    part_col = None
    desc_col = None
    qty_col = None
    unit_price_col = None
    total_price_col = None

    for i, cell in enumerate(header_cells):
        cl = cell.lower().strip()
        if any(kw in cl for kw in ['part n', 'part#', 'model', 'cat n', 'cat#', 'cat.', 'p/n', 'item code']):
            part_col = i
        elif any(kw in cl for kw in ['description', 'desc', 'particulars', 'specification', 'material']):
            desc_col = i
        elif any(kw in cl for kw in ['qty', 'quantity', 'qnty']):
            qty_col = i
        elif 'unit' in cl and 'price' in cl or cl in ('rate', 'u/p', 'unit rate'):
            unit_price_col = i
        elif 'total' in cl and ('price' in cl or 'amount' in cl) or cl in ('amount', 'total'):
            total_price_col = i

    # Defaults if not found explicitly
    if part_col is None:
        # Assume column 0 or 1 (after a serial number column)
        if header_cells and re.match(r'(?:sl|s\.?n|no|item|#)', header_cells[0].lower().strip()):
            part_col = 1
        else:
            part_col = 0
    if desc_col is None:
        desc_col = part_col + 1 if part_col + 1 < len(header_cells) else None

    return part_col, desc_col, qty_col, unit_price_col, total_price_col


def _is_valid_part_number(text: str) -> bool:
    """Check if a string looks like a valid product part number.

    Accepts:
      - Simplex standard: 4098-5265, 2084-9001, 6010-300
      - Panel families: 4100ES, 4010ES
      - Alphanumeric codes: VEP, EL3RSPK, 49WPBB-AVVOWR, LQ 350, 4190
      - Other manufacturers: FMM-1, VESDA-E-VEU, etc.

    Rejects:
      - Pure numbers that look like prices/quantities
      - Common English words
      - Currency codes, units of measure
    """
    if not text or len(text) < 2:
        return False

    clean = text.strip()

    # Reject pure numbers (prices, quantities, serial numbers > 5 digits)
    if re.match(r'^\d+([,.]\d+)*$', clean):
        # Allow 3-5 digit numbers that could be short part codes (e.g., 4190)
        if re.match(r'^\d{3,5}$', clean):
            val = int(clean)
            # Reject if it looks like a price (> 10000) or qty (< 10)
            if val < 100 or val > 99999:
                return False
            # Accept 3-5 digit codes that are plausible part numbers
            return True
        return False

    # Check known non-standard parts first (whitelist)
    if clean.upper() in KNOWN_NONSTANDARD_PARTS or clean in KNOWN_NONSTANDARD_PARTS:
        return True

    # Standard Simplex: NNNN-NNN or NNNN-NNNN
    if _RE_SIMPLEX_STD.fullmatch(clean):
        return True

    # Panel families
    if _RE_PANEL_FAMILY.fullmatch(clean):
        return True

    # Reject noise words
    if clean.upper() in _NOISE_WORDS:
        return False

    # Reject if it's all lowercase (probably a description word)
    if clean.islower():
        return False

    # Reject if it looks like a sentence fragment (> 3 space-separated words)
    words = clean.split()
    if len(words) > 3:
        return False

    # Accept alphanumeric codes: mix of letters and digits, or hyphenated codes
    if re.match(r'^[A-Z0-9][-A-Z0-9]*[A-Z0-9]$', clean, re.I) and len(clean) >= 2:
        # Must contain at least one letter (not just digits-dash-digits unless matching simplex)
        if re.search(r'[A-Za-z]', clean):
            return True
        # Pure digits-dash-digits: accept if reasonable format
        if re.match(r'^\d{3,5}-\d{1,5}$', clean):
            return True

    # Accept "LETTERS DIGITS" format (e.g., "LQ 350")
    if re.match(r'^[A-Z]{2,}\s+\d+$', clean, re.I):
        return True

    # Accept 2-3 uppercase letters alone (VEP, etc.) — but only if not in noise
    if re.match(r'^[A-Z]{2,8}$', clean) and clean not in _NOISE_WORDS:
        # Additional check: very short codes (2-3 chars) are risky
        # Only accept if they're in our known list or look product-like
        if len(clean) <= 3:
            return clean in KNOWN_NONSTANDARD_PARTS
        return True

    return False


def _looks_like_serial(text: str) -> bool:
    """Check if text looks like a serial/sequence number (1, 2, 3...)."""
    return bool(re.match(r'^\d{1,3}$', text.strip()))


def _is_subtotal_or_heading(part_text: str, cells: list[str]) -> bool:
    """Detect subtotal, heading, or non-data rows."""
    combined = ' '.join(cells).lower()
    if any(kw in combined for kw in ['bill ', 'total', 'sub-total', 'subtotal',
                                      'grand total', 'option', 'section',
                                      'carry forward', 'brought forward',
                                      'continued', 'page total']):
        # Only if the part_text itself contains these keywords
        pt = part_text.lower()
        if any(kw in pt for kw in ['bill', 'total', 'sub', 'option', 'section',
                                    'carry', 'brought', 'continued', 'page']):
            return True
    return False


def _safe_cell(cells: list[str], idx: int | None) -> str:
    """Safely get a cell value, supporting negative indices."""
    if idx is None:
        return ''
    try:
        return cells[idx]
    except IndexError:
        return ''


def _parse_qty(text: str, part_number: str) -> float:
    """Parse quantity from a cell value."""
    if not text:
        return 1.0
    clean = text.strip()
    m = re.match(r'^(\d+(?:\.\d+)?)', clean)
    if m:
        val = float(m.group(1))
        # Sanity check: qty should be 1-9999 and not be part of the part number
        if 0.5 <= val <= 9999:
            return val
    return 1.0


def _extract_prices_from_cells(cells: list[str], part_col: int | None,
                                desc_col: int | None, qty_col: int | None) -> tuple:
    """Extract unit price and total price from table cells."""
    unit_price = None
    total_price = None

    # Collect numeric values from cells that aren't part/desc/qty columns
    skip_cols = {part_col, desc_col, qty_col}
    price_candidates = []

    for i, cell in enumerate(cells):
        if i in skip_cols:
            continue
        # Parse price: "1,234.56" or "1234.56" or "1234"
        clean = cell.strip().replace(',', '')
        m = re.match(r'^(\d+(?:\.\d{1,2})?)$', clean)
        if m:
            val = float(m.group(1))
            if val > 0:
                price_candidates.append(val)

    if len(price_candidates) >= 2:
        # Last two numeric columns are typically unit price and total price
        unit_price = price_candidates[-2]
        total_price = price_candidates[-1]
    elif len(price_candidates) == 1:
        total_price = price_candidates[0]

    return unit_price, total_price


def _extract_description_from_text(line: str, part: str) -> str:
    """Extract description text near a part number (for non-table lines)."""
    clean = re.sub(r'\|', ' ', line)
    clean = re.sub(r'\s+', ' ', clean).strip()

    idx = clean.find(part)
    if idx >= 0:
        after = clean[idx + len(part):].strip(' :-–—')
        before = clean[:idx].strip(' :-–—')
        desc = after if len(after) > len(before) else before
        desc = PRICE_RE.sub('', desc).strip()
        return desc[:300] if desc else part

    return part


def _extract_quantity_from_text(line: str, part: str) -> float:
    """Extract quantity near a part number in a non-table line."""
    nums = re.findall(r'\b(\d{1,4})\b', line)
    part_segments = part.split('-')
    for n in nums:
        val = int(n)
        if 1 <= val <= 5000 and n not in part_segments:
            return float(val)
    return 1.0


def _classify_device(desc: str, part: str) -> str:
    """Classify a BOQ item by device class — handles all manufacturer part formats."""
    desc_lower = desc.lower()
    part_upper = part.upper()
    part_prefix = part.split('-')[0]

    # ── Control panel / FACP ──
    if part_upper in ('4100ES', '4010ES', '4007ES') or \
       'control panel' in desc_lower or 'facp' in desc_lower or \
       'mfacp' in desc_lower or 'fire alarm panel' in desc_lower:
        return 'facp'

    # ── Repeater / annunciator ──
    if 'repeater' in desc_lower or 'annunciator' in desc_lower or part_prefix == '4603':
        return 'repeater'

    # ── Graphics / software ──
    if 'graphics' in desc_lower or 'software' in desc_lower or \
       part_upper.startswith('4190') or 'tsw' in desc_lower:
        return 'graphics'

    # ── Aspirating smoke detector (ASD / VESDA) ──
    if part_upper in ('VEP',) or 'aspirat' in desc_lower or \
       'asd' in desc_lower or 'vesda' in desc_lower or \
       'air sampl' in desc_lower or 'pipe asd' in desc_lower:
        return 'asd_detector'

    # ── Beam detector ──
    if 'beam' in desc_lower or part.startswith('6010'):
        return 'beam_detector'

    # ── Generic panel ──
    if part_prefix in ('4100', '4010', '4007', '4008') or \
       'panel' in desc_lower or 'controller' in desc_lower:
        return 'panel'

    # ── Detection ──
    if 'detector' in desc_lower or 'sensor' in desc_lower or part_prefix == '4098':
        return 'detector'

    # ── Base ──
    if 'base' in desc_lower and 'sounder' not in desc_lower:
        return 'base'

    # ── MCP / Pull station ──
    if 'call point' in desc_lower or 'pull station' in desc_lower or \
       'mcp' in desc_lower or part_prefix == '4099':
        return 'mcp'

    # ── Notification (horn, strobe, speaker, flasher) ──
    if any(kw in desc_lower for kw in ['horn', 'strobe', 'sounder', 'speaker',
                                        'flasher', 'notification', 'siren', 'bell']):
        return 'notification'

    # ── Back box ──
    if 'back box' in desc_lower or 'backbox' in desc_lower or \
       'bb for' in desc_lower or part_upper.startswith('49WPBB'):
        return 'back_box'

    # ── Weatherproof speaker (EL3RSPK etc.) ──
    if part_upper in ('EL3RSPK',):
        return 'notification'

    # ── Module ──
    if 'module' in desc_lower or 'card' in desc_lower or part_prefix in ('4090', '4082'):
        return 'module'

    # ── Isolator ──
    if 'isolator' in desc_lower:
        return 'isolator'

    # ── Fire fighters telephone ──
    if 'phone' in desc_lower or 'telephone' in desc_lower or \
       'fft' in desc_lower or part_prefix == '2084':
        return 'fft'

    # ── Remote alarm indicator ──
    if 'indicator' in desc_lower or part_prefix == '2098':
        return 'indicator'

    # ── NAC extender / power ──
    if 'nac ext' in desc_lower or 'power boost' in desc_lower or part_prefix == '4009':
        return 'nac_extender'

    # ── Power supply ──
    if any(kw in desc_lower for kw in ['battery', 'charger', 'power supply', 'transformer']):
        return 'power_supply'

    # ── Cable ──
    if 'cable' in desc_lower or 'wire' in desc_lower:
        return 'cable'

    # ── Printer ──
    if 'printer' in desc_lower or part_upper.startswith('LQ'):
        return 'printer'

    return 'accessory'


def _infer_protocol(items: list[dict]) -> str | None:
    """Infer protocol family from BOQ parts."""
    for item in items:
        desc = item['description'].lower()
        if 'mx' in desc or '-mx' in item['part_number'].lower():
            return 'MX'
        if 'idnet' in desc or 'id net' in desc:
            return 'IDNET'
    return None


def _infer_panel_family(items: list[dict], full_text: str = '') -> str | None:
    """Infer panel family from BOQ parts and full document text."""
    # Check line items first
    for item in items:
        part = item['part_number']
        desc = item['description'].lower()
        if part.startswith('4100') or '4100es' in desc or '4100 es' in desc:
            return '4100ES'
        if part.startswith('4010') or '4010es' in desc or '4010 es' in desc:
            return '4010ES'
        if part.startswith('4007') or '4007es' in desc or '4007 es' in desc:
            return '4007ES'
    # Check full quotation text for panel references
    text_lower = full_text.lower()
    if '4100es' in text_lower or '4100 es' in text_lower or '4100-es' in text_lower:
        return '4100ES'
    if '4010es' in text_lower or '4010 es' in text_lower:
        return '4010ES'
    if '4007es' in text_lower or '4007 es' in text_lower:
        return '4007ES'
    return None
