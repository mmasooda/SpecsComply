"""Spec ingestion pipeline v2: Consultant PDF → hierarchical sections → paragraphs → clause atoms.

FIXES from user feedback:
  1. Strip headers/footers (repeated text across pages)
  2. Preserve paragraph hierarchy (1.3 → A → 1 → a)
  3. Don't merge sub-items into parent
  4. Don't truncate text
  5. Don't lose sub-paragraphs (E was missing)
  6. Use LLM (Gemma4 local + Gemini fallback) for classification
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)

# ============================================================
# Header/footer detection patterns
# ============================================================
HEADER_FOOTER_PATTERNS = [
    re.compile(r'^\s*\d{5}-.*System\s*$', re.I),           # "16721-Fire Alarm System"
    re.compile(r'^\s*Page\s+\d+\s*$', re.I),                # "Page 1"
    re.compile(r'^\s*Page\s+\d+\s+of\s+\d+', re.I),         # "Page 2 of 29"
    re.compile(r'^\s*khaledalfagih\b', re.I),                # Consultant name repeated
    re.compile(r'^\s*\d+\s*of\s*\d+\s*$', re.I),            # "1 of 27"
    re.compile(r'^\s*Section\s+\d+\s*$', re.I),             # "Section 16721"
    re.compile(r'^\s*Rev\s+\d+\s+\d+\s+\d+', re.I),        # "Rev 00 28 0003 Page 1 of 29 Dated:"
    re.compile(r'^\s*Dated:\s+\d+\s+\w+\s+\d{4}', re.I),   # "Dated: 17 March 2025"
    re.compile(r'^\s*\d{4}-[A-Za-z]+-[A-Za-z]+-[A-Za-z]+-\d+', re.I),  # "3032-Ckr-Spc-Mep-00001"
    re.compile(r'^\s*End\s+Of\s+Section', re.I),             # "End Of Section 28 0003"
]

# TOC entry pattern: "1.01 SECTION INCLUDES...2", "2.01 FIRE ALARM SYSTEM...5"
TOC_ENTRY_RE = re.compile(r'^.*\.\.\.\s*\d+\s*$')

# ============================================================
# Paragraph hierarchy patterns
# ============================================================
# Major section: "1.3", "2.1", "PART 1"
MAJOR_SECTION_RE = re.compile(r'^(?:PART\s+\d+|(\d+\.\d+))\s+[A-Z]')
# Lettered sub-para: "A.", "B.", "C." etc
LETTER_PARA_RE = re.compile(r'^([A-Z])\.\s+')
# Numbered sub-item: "1.", "2.", "3." etc (under a lettered para)
NUMBERED_ITEM_RE = re.compile(r'^(\d+)\.\s+')
# Lower-case lettered: "a.", "b." etc
LOWER_LETTER_RE = re.compile(r'^([a-z])\.\s+')


def ingest_consultant_spec(
    pg_db,
    mistral_api_key: str,
    spec_pdf_path: str | Path,
    project_id: str,
    org_id: str = '00000000-0000-0000-0000-000000000001',
) -> dict:
    """Ingest a consultant spec PDF with proper hierarchy preservation."""
    from .kb_pipeline_pg import _mistral_ocr, sanitize_text
    from ..util import sha256_file

    spec_pdf_path = Path(spec_pdf_path)
    logger.info('Ingesting consultant spec: %s', spec_pdf_path.name)

    ocr_result = _mistral_ocr(mistral_api_key, spec_pdf_path)
    ocr_pages = ocr_result.get('pages', [])
    logger.info('OCR complete: %d pages', len(ocr_pages))

    # Insert source document
    doc_id = str(uuid.uuid4())
    content_hash = sha256_file(spec_pdf_path) if spec_pdf_path.exists() else None
    pg_db.execute(
        'INSERT INTO source_documents (document_id, organisation_id, project_id, doc_kind, title, '
        'filename, content_hash, mime_type, page_count, trust_tier, ocr_engine, ocr_model, '
        'source_path, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
        (doc_id, org_id, project_id, 'spec', spec_pdf_path.stem, spec_pdf_path.name,
         content_hash, 'application/pdf', len(ocr_pages), 'PROJECT',
         'mistral', ocr_result.get('model'), str(spec_pdf_path), 'extracted'),
    )

    # Insert pages
    for page_data in ocr_pages:
        page_no = page_data.get('index', 0) + 1
        markdown = sanitize_text(page_data.get('markdown', ''))
        dims = page_data.get('dimensions', {})
        page_id = str(uuid.uuid4())
        pg_db.execute(
            'INSERT INTO document_pages (page_id, document_id, organisation_id, page_no, '
            'ocr_markdown, ocr_text_plain, width, height, char_count) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (page_id, doc_id, org_id, page_no, markdown, markdown,
             dims.get('width'), dims.get('height'), len(markdown)),
        )

    # Combine all pages, strip headers/footers
    page_texts = [sanitize_text(p.get('markdown', '')) for p in ocr_pages]
    repeated = _detect_repeated_lines(page_texts)
    clean_lines = []
    for page_text in page_texts:
        for line in page_text.split('\n'):
            stripped = line.strip()
            if _is_header_footer(stripped, repeated):
                continue
            clean_lines.append(line)

    combined = '\n'.join(clean_lines)

    # Parse hierarchical structure
    sections, paragraphs = _parse_hierarchical_spec(combined)

    # Insert sections
    section_map = {}
    for sec in sections:
        sec_id = str(uuid.uuid4())
        section_map[sec['key']] = sec_id
        parent_id = section_map.get(sec.get('parent_key'))
        pg_db.execute(
            'INSERT INTO spec_sections (section_id, project_id, organisation_id, document_id, '
            'parent_section_id, section_number, title, depth, sort_order) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (sec_id, project_id, org_id, doc_id, parent_id, sec.get('number'),
             sec['title'], sec.get('depth', 0), sec.get('sort_order', 0)),
        )

    # Insert paragraphs and atoms
    para_count = 0
    atom_count = 0
    for idx, para in enumerate(paragraphs):
        para_id = str(uuid.uuid4())
        sec_id = section_map.get(para.get('section_key'))
        pg_db.execute(
            'INSERT INTO spec_paragraphs (paragraph_id, project_id, organisation_id, document_id, '
            'section_id, paragraph_ref, text, sort_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
            (para_id, project_id, org_id, doc_id, sec_id, para.get('ref'), para['text'], idx),
        )
        para_count += 1

        # Classify atom using LLM
        atom_id = str(uuid.uuid4())
        classification = _classify_atom_llm(para['text'], para.get('ref', ''))
        standards = _extract_standards(para['text'])
        pg_db.execute(
            'INSERT INTO clause_atoms (atom_id, project_id, organisation_id, paragraph_id, '
            'ordinal, text, normalized_text, axis_a, axis_b, axis_c, axis_d, '
            'obligation_strength, subject_entity, standards_refs) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
            (atom_id, project_id, org_id, para_id, 0,
             para['text'], para['text'].lower().strip(),
             classification['axis_a'], classification['axis_b'],
             classification['axis_c'], classification['axis_d'],
             classification['obligation_strength'],
             classification.get('subject_entity'),
             standards),
        )
        atom_count += 1

    result = {
        'document_id': doc_id, 'pages': len(ocr_pages),
        'sections': len(sections), 'paragraphs': para_count, 'atoms': atom_count,
    }
    logger.info('Spec ingestion: %d pages, %d sections, %d paragraphs, %d atoms',
                len(ocr_pages), len(sections), para_count, atom_count)
    return result


def _detect_repeated_lines(page_texts: list[str]) -> set[str]:
    """Detect lines that repeat across multiple pages (headers/footers)."""
    first_lines = Counter()
    last_lines = Counter()
    all_lines = Counter()

    for text in page_texts:
        lines = [l.strip() for l in text.split('\n') if l.strip()]
        if not lines:
            continue
        first_lines[lines[0]] += 1
        last_lines[lines[-1]] += 1
        for l in lines[:3]:
            all_lines[l] += 1
        for l in lines[-3:]:
            all_lines[l] += 1

    threshold = max(2, len(page_texts) // 3)
    repeated = set()
    for line, count in all_lines.items():
        if count >= threshold and len(line) < 100:
            repeated.add(line)
    return repeated


def _is_header_footer(line: str, repeated: set[str]) -> bool:
    """Check if a line is a header/footer or TOC entry to be stripped."""
    if not line:
        return False
    if line in repeated:
        return True
    for pattern in HEADER_FOOTER_PATTERNS:
        if pattern.match(line):
            return True
    # TOC entries: text ending with "...N" (page number)
    if TOC_ENTRY_RE.match(line):
        return True
    return False


def _parse_hierarchical_spec(text: str) -> tuple[list[dict], list[dict]]:
    """Parse spec text preserving full hierarchy: section → para → sub-item.

    Each lettered paragraph (A., B., C.) is a separate row.
    Each numbered sub-item (1., 2., 3.) is a separate row under its parent.
    Nothing is merged or truncated.
    """
    sections = []
    paragraphs = []
    current_major_section = None
    current_major_key = None
    sort_order = 0

    lines = text.split('\n')
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        i += 1

        if not stripped:
            continue

        # Detect major section heading (e.g., "1.3 SYSTEM DESCRIPTION")
        major_match = re.match(r'^(?:#+ *)?(\d+\.\d+)\s+(.+)', stripped)
        if major_match:
            num = major_match.group(1)
            title = major_match.group(2).strip()
            key = f'sec_{num}'
            sort_order += 1
            sections.append({
                'key': key, 'number': num, 'title': title,
                'depth': 0, 'sort_order': sort_order,
            })
            # ALSO add heading as a paragraph row so it appears in Excel
            paragraphs.append({
                'text': f'{num} {title}',
                'ref': num,
                'section_key': key,
                'depth': 0,
                'is_heading': True,
            })
            current_major_section = title
            current_major_key = key
            continue

        # Detect all-caps heading (e.g., "PART 1 - GENERAL")
        part_match = re.match(r'^(PART\s+\d+)\s*[-–—]\s*(.+)', stripped, re.I)
        if part_match:
            title = f'{part_match.group(1)} - {part_match.group(2)}'
            key = f'sec_{part_match.group(1).lower().replace(" ","_")}'
            sort_order += 1
            sections.append({'key': key, 'title': title, 'depth': 0, 'sort_order': sort_order})
            paragraphs.append({'text': title, 'ref': part_match.group(1), 'section_key': key, 'depth': 0, 'is_heading': True})
            current_major_section = title
            current_major_key = key
            continue

        if stripped.isupper() and 5 < len(stripped) < 80 and not LETTER_PARA_RE.match(stripped):
            key = f'sec_{stripped[:30].lower().replace(" ","_")}'
            sort_order += 1
            sections.append({
                'key': key, 'title': stripped.title(),
                'depth': 0, 'sort_order': sort_order, 'parent_key': current_major_key,
            })
            current_major_section = stripped.title()
            current_major_key = key
            continue

        # Detect heading with # markdown
        if stripped.startswith('#'):
            title = stripped.lstrip('#').strip()
            num_match = re.match(r'^(\d+\.\d+)\s*(.*)', title)
            num = num_match.group(1) if num_match else None
            clean = num_match.group(2) if num_match else title
            key = f'sec_{(num or clean[:20]).lower().replace(" ","_")}'
            sort_order += 1
            heading_text = f'{num} {clean}'.strip() if num else clean or title
            sections.append({
                'key': key, 'number': num, 'title': clean or title,
                'depth': 0, 'sort_order': sort_order,
            })
            # Add heading as paragraph row
            paragraphs.append({
                'text': heading_text,
                'ref': num,
                'section_key': key,
                'depth': 0,
                'is_heading': True,
            })
            current_major_section = clean or title
            current_major_key = key
            continue

        # Detect lettered paragraph: "A. General: ..."
        letter_match = LETTER_PARA_RE.match(stripped)
        if letter_match:
            # Collect full paragraph text (may span multiple lines until next A-Z. or numbered item)
            para_text = stripped
            while i < len(lines):
                next_line = lines[i].strip()
                if not next_line:
                    i += 1
                    break
                # Stop if next line starts a new lettered para, numbered item, or section
                if LETTER_PARA_RE.match(next_line) or MAJOR_SECTION_RE.match(next_line):
                    break
                if NUMBERED_ITEM_RE.match(next_line):
                    break
                if next_line.startswith('#'):
                    break
                if next_line.isupper() and 5 < len(next_line) < 80:
                    break
                para_text += '\n' + next_line
                i += 1

            ref_prefix = f'{letter_match.group(1)}.'
            paragraphs.append({
                'text': para_text,
                'ref': ref_prefix,
                'section_key': current_major_key,
                'depth': 1,
            })
            continue

        # Detect numbered sub-item: "1. Detailed floor layouts..."
        num_match = NUMBERED_ITEM_RE.match(stripped)
        if num_match:
            para_text = stripped
            while i < len(lines):
                next_line = lines[i].strip()
                if not next_line:
                    i += 1
                    break
                if LETTER_PARA_RE.match(next_line) or NUMBERED_ITEM_RE.match(next_line):
                    break
                if LOWER_LETTER_RE.match(next_line):
                    break
                if MAJOR_SECTION_RE.match(next_line) or next_line.startswith('#'):
                    break
                if next_line.isupper() and 5 < len(next_line) < 80:
                    break
                para_text += ' ' + next_line
                i += 1

            paragraphs.append({
                'text': para_text,
                'ref': f'{num_match.group(1)}.',
                'section_key': current_major_key,
                'depth': 2,
            })
            continue

        # Detect lower-case lettered sub-sub-item: "a. The signal from..."
        lower_match = LOWER_LETTER_RE.match(stripped)
        if lower_match:
            para_text = stripped
            while i < len(lines):
                next_line = lines[i].strip()
                if not next_line:
                    i += 1
                    break
                if LETTER_PARA_RE.match(next_line) or NUMBERED_ITEM_RE.match(next_line):
                    break
                if LOWER_LETTER_RE.match(next_line):
                    break
                if MAJOR_SECTION_RE.match(next_line) or next_line.startswith('#'):
                    break
                if next_line.isupper() and 5 < len(next_line) < 80:
                    break
                para_text += ' ' + next_line
                i += 1

            paragraphs.append({
                'text': para_text,
                'ref': f'{lower_match.group(1)}.',
                'section_key': current_major_key,
                'depth': 3,
            })
            continue

        # Regular paragraph (continuation text)
        para_text = stripped
        while i < len(lines):
            next_line = lines[i].strip()
            if not next_line:
                i += 1
                break
            if LETTER_PARA_RE.match(next_line) or NUMBERED_ITEM_RE.match(next_line):
                break
            if MAJOR_SECTION_RE.match(next_line) or next_line.startswith('#'):
                break
            if next_line.isupper() and 5 < len(next_line) < 80:
                break
            para_text += ' ' + next_line
            i += 1

        if len(para_text) > 10:
            paragraphs.append({
                'text': para_text,
                'ref': None,
                'section_key': current_major_key,
                'depth': 0,
            })

    return sections, paragraphs


# ============================================================
# LLM-based classification (Gemma4 local + Gemini fallback)
# ============================================================

GEMMA4_URL = os.getenv('GEMMA4_URL', 'http://localhost:1234/v1/chat/completions')
GEMINI_API_KEY = None

CLASSIFY_PROMPT = """You are a fire alarm spec compliance classifier. Classify this spec clause into exactly these categories. Reply ONLY with a JSON object, no explanation.

Clause: "{text}"

Reply format:
{{"axis_a": "<domain>", "axis_b": "<obligation>", "axis_c": "<owner>", "axis_d": "<evidence>", "obligation_strength": "<strength>", "subject_entity": "<entity>"}}

axis_a options: ADMINISTRATIVE_CONTRACTUAL, CODES_STANDARDS_AUTHORITY, SCOPE_RESPONSIBILITY, EXISTING_SYSTEM_CUTOVER, BASIS_OF_DESIGN, SYSTEM_ARCHITECTURE, PANELS_REPEATERS_ECC, NETWORK_PROTOCOL_INTEGRATION, DETECTION_DEVICES, MANUAL_INITIATION, NOTIFICATION_EVACUATION_VOICE, TELEPHONE_EMERGENCY_COMMS, INTERFACES_CONTROLS_CAUSE_EFFECT, POWER_BATTERY_ELECTRICAL, CABLING_CONTAINMENT_CONDUIT, INSTALLATION_MOUNTING_SPACING, PROGRAMMING_ZONING_SOFTWARE, TESTING_COMMISSIONING, DOCUMENTATION_SUBMITTALS_TRAINING, WARRANTY_MAINTENANCE_SLA, SPECIAL_HAZARD_SUPPRESSION

axis_b options: comply, provide, supply, install, supervise, coordinate, submit, test, witness, train, maintain, certify, monitor_control_interface

axis_c options: SIMPLEX_SUPPLY, SIMPLEX_PROGRAMMING_TC, SIMPLEX_SUPERVISION, MEP_CONTRACTOR, OTHER_SPECIALIST, OWNER_OPERATOR, AHJ_AUTHORITY_DEPENDENT

axis_d options: DATASHEET, CATALOG, LISTING_CERTIFICATE, PROJECT_BOM, SHOP_DRAWING, CAUSE_EFFECT_MATRIX, METHOD_STATEMENT, TEST_REPORT, MAINTENANCE_CONTRACT, SPECGEN_CORPUS, HUMAN_JUDGMENT_REQUIRED

obligation_strength options: SHALL, MUST, SHOULD, MAY, WILL

subject_entity: the main fire alarm component mentioned (detector, panel, module, mcp, cable, battery, speaker, strobe, etc.) or null if none"""


def _classify_atom_llm(text: str, ref: str = '') -> dict:
    """Classify a clause atom using local Gemma4 LLM, with Gemini fallback."""
    # Try local Gemma4 first
    result = _call_gemma4(text)
    if result:
        return result

    # Fallback to Gemini API
    result = _call_gemini(text)
    if result:
        return result

    # Final fallback: keyword heuristic
    return _classify_heuristic(text)


def _call_gemma4(text: str) -> dict | None:
    """Call local Gemma4 model via OpenAI-compatible API."""
    import urllib.request
    try:
        payload = {
            'model': 'default',
            'messages': [{'role': 'user', 'content': CLASSIFY_PROMPT.format(text=text[:500])}],
            'temperature': 0.0,
            'max_tokens': 200,
        }
        body = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(
            GEMMA4_URL, data=body,
            headers={'Content-Type': 'application/json'}, method='POST',
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        content = data['choices'][0]['message']['content']
        # Extract JSON from response
        json_match = re.search(r'\{[^}]+\}', content, re.DOTALL)
        if json_match:
            parsed = json.loads(json_match.group())
            # Validate required fields
            if 'axis_a' in parsed and 'axis_b' in parsed:
                return {
                    'axis_a': parsed.get('axis_a', 'UNCLASSIFIED'),
                    'axis_b': parsed.get('axis_b', 'comply'),
                    'axis_c': parsed.get('axis_c', 'SIMPLEX_SUPPLY'),
                    'axis_d': parsed.get('axis_d', 'DATASHEET'),
                    'obligation_strength': parsed.get('obligation_strength', 'SHALL'),
                    'subject_entity': parsed.get('subject_entity'),
                }
    except Exception as exc:
        logger.debug('Gemma4 classification failed: %s', exc)
    return None


def _call_gemini(text: str) -> dict | None:
    """Call Gemini API as fallback when local LLM fails."""
    global GEMINI_API_KEY
    if GEMINI_API_KEY is None:
        key_file = Path('/mnt/c/old_pc/simplexdata/Mistral.txt')
        if key_file.exists():
            for line in key_file.read_text().strip().split('\n'):
                if 'gemini' in line.lower():
                    GEMINI_API_KEY = line.strip().split()[-1]
                    break
        if not GEMINI_API_KEY:
            GEMINI_API_KEY = ''

    if not GEMINI_API_KEY:
        return None

    import urllib.request
    try:
        url = f'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={GEMINI_API_KEY}'
        payload = {
            'contents': [{'parts': [{'text': CLASSIFY_PROMPT.format(text=text[:500])}]}],
            'generationConfig': {'temperature': 0.0, 'maxOutputTokens': 200},
        }
        body = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        content = data['candidates'][0]['content']['parts'][0]['text']
        json_match = re.search(r'\{[^}]+\}', content, re.DOTALL)
        if json_match:
            parsed = json.loads(json_match.group())
            if 'axis_a' in parsed:
                return {
                    'axis_a': parsed.get('axis_a', 'UNCLASSIFIED'),
                    'axis_b': parsed.get('axis_b', 'comply'),
                    'axis_c': parsed.get('axis_c', 'SIMPLEX_SUPPLY'),
                    'axis_d': parsed.get('axis_d', 'DATASHEET'),
                    'obligation_strength': parsed.get('obligation_strength', 'SHALL'),
                    'subject_entity': parsed.get('subject_entity'),
                }
    except Exception as exc:
        logger.debug('Gemini classification failed: %s', exc)
    return None


def _classify_heuristic(text: str) -> dict:
    """Fallback keyword-based classification."""
    lowered = text.lower()

    # Axis A
    axis_a = 'UNCLASSIFIED'
    if any(kw in lowered for kw in ['detector', 'sensor', 'smoke', 'heat', 'beam', 'duct', 'aspiration']):
        axis_a = 'DETECTION_DEVICES'
    elif any(kw in lowered for kw in ['panel', 'facu', 'facp', 'controller', 'repeater', 'annunciator']):
        axis_a = 'PANELS_REPEATERS_ECC'
    elif any(kw in lowered for kw in ['horn', 'strobe', 'speaker', 'sounder', 'notification', 'evacuation', 'voice']):
        axis_a = 'NOTIFICATION_EVACUATION_VOICE'
    elif any(kw in lowered for kw in ['cable', 'conduit', 'wiring', 'containment', 'emt']):
        axis_a = 'CABLING_CONTAINMENT_CONDUIT'
    elif any(kw in lowered for kw in ['install', 'mount', 'spacing', 'height', 'fixing']):
        axis_a = 'INSTALLATION_MOUNTING_SPACING'
    elif any(kw in lowered for kw in ['test', 'commission', 'witness', 'acceptance']):
        axis_a = 'TESTING_COMMISSIONING'
    elif any(kw in lowered for kw in ['submittal', 'drawing', 'training', 'manual', 'document', 'shop drawing']):
        axis_a = 'DOCUMENTATION_SUBMITTALS_TRAINING'
    elif any(kw in lowered for kw in ['warranty', 'maintenance', 'spare', 'service']):
        axis_a = 'WARRANTY_MAINTENANCE_SLA'
    elif any(kw in lowered for kw in ['nfpa', 'ul ', 'en 54', 'listed', 'approved', 'code', 'standard']):
        axis_a = 'CODES_STANDARDS_AUTHORITY'
    elif any(kw in lowered for kw in ['call point', 'pull station', 'mcp', 'break glass']):
        axis_a = 'MANUAL_INITIATION'
    elif any(kw in lowered for kw in ['interface', 'hvac', 'damper', 'elevator', 'lift', 'door', 'shutdown']):
        axis_a = 'INTERFACES_CONTROLS_CAUSE_EFFECT'
    elif any(kw in lowered for kw in ['battery', 'charger', 'power supply', 'voltage']):
        axis_a = 'POWER_BATTERY_ELECTRICAL'
    elif any(kw in lowered for kw in ['network', 'bacnet', 'protocol', 'tcp', 'remote monitoring']):
        axis_a = 'NETWORK_PROTOCOL_INTEGRATION'

    # Axis B
    axis_b = 'comply'
    if any(kw in lowered for kw in ['install', 'mount', 'fix']):
        axis_b = 'install'
    elif any(kw in lowered for kw in ['provide', 'furnish', 'include']):
        axis_b = 'provide'
    elif any(kw in lowered for kw in ['submit', 'drawing', 'document']):
        axis_b = 'submit'
    elif any(kw in lowered for kw in ['test', 'commission']):
        axis_b = 'test'

    # Axis C
    axis_c = 'SIMPLEX_SUPPLY'
    if any(kw in lowered for kw in ['by others', 'by mep', 'by contractor', 'main contractor']):
        axis_c = 'MEP_CONTRACTOR'

    # Axis D
    axis_d = 'DATASHEET'
    if any(kw in lowered for kw in ['drawing', 'shop drawing']):
        axis_d = 'SHOP_DRAWING'
    elif any(kw in lowered for kw in ['ul', 'en ', 'nfpa', 'listed']):
        axis_d = 'LISTING_CERTIFICATE'
    elif any(kw in lowered for kw in ['test', 'witness']):
        axis_d = 'TEST_REPORT'

    # Strength
    strength = 'SHALL'
    if re.search(r'\bshould\b', text, re.I):
        strength = 'SHOULD'
    elif re.search(r'\bmay\b', text, re.I):
        strength = 'MAY'

    # Subject
    subject = None
    for kw in ['detector', 'sensor', 'panel', 'module', 'call point', 'speaker', 'strobe', 'horn', 'cable', 'battery']:
        if kw in lowered:
            subject = kw
            break

    return {
        'axis_a': axis_a, 'axis_b': axis_b, 'axis_c': axis_c, 'axis_d': axis_d,
        'obligation_strength': strength, 'subject_entity': subject,
    }


def _extract_standards(text: str) -> list:
    """Extract referenced standards from text."""
    from .kb_pipeline_pg import STANDARD_RE
    return [s.upper() for s in STANDARD_RE.findall(text)]
