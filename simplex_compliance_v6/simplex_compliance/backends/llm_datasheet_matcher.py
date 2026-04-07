"""LLM-enhanced datasheet matcher using local Ministral-8B model via Ollama.

When the rule-based mapper in part_datasheet_mapper.py can't find a datasheet
for a BOQ part, this module uses a local LLM to:
  1. Read the part description and available datasheet titles
  2. Intelligently match parts to datasheets using domain knowledge
  3. Handle cases like "2098-9808 Remote LED is in TrueAlarm Sensors datasheet"

Runs on CPU via Ollama — no GPU required.
"""
from __future__ import annotations

import json
import logging
import urllib.request
import urllib.error

logger = logging.getLogger(__name__)

OLLAMA_URL = 'http://127.0.0.1:11434/api/generate'
OLLAMA_MODEL = 'ministral-8b'


def _call_ollama(prompt: str, max_tokens: int = 512) -> str | None:
    """Call local Ollama model. Returns None if Ollama is unavailable."""
    try:
        payload = json.dumps({
            'model': OLLAMA_MODEL,
            'prompt': prompt,
            'stream': False,
            'options': {
                'temperature': 0.1,
                'num_predict': max_tokens,
            },
        }).encode('utf-8')
        req = urllib.request.Request(
            OLLAMA_URL, data=payload,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        return data.get('response', '').strip()
    except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
        logger.debug('Ollama not available: %s', exc)
        return None
    except Exception as exc:
        logger.warning('Ollama call failed: %s', exc)
        return None


def enhance_datasheet_map(
    pg_db,
    org_id: str,
    boq_parts: list[dict],
    rule_based_map: dict[str, dict],
) -> dict[str, dict]:
    """Enhance the rule-based datasheet map using LLM for unmatched parts.

    For parts that the rule-based mapper couldn't match, asks the local LLM
    to suggest which available datasheet might cover the part.

    Args:
        pg_db: Database connection
        org_id: Organisation ID
        boq_parts: List of dicts with 'part_number' and 'description'
        rule_based_map: Existing mappings from build_part_datasheet_map()

    Returns:
        Enhanced mapping dict (superset of rule_based_map)
    """
    # Find unmatched parts
    unmatched = []
    for item in boq_parts:
        pn = item['part_number']
        if pn not in rule_based_map:
            unmatched.append(item)

    if not unmatched:
        logger.info('All parts already mapped — LLM enhancement not needed')
        return rule_based_map

    # Check if Ollama is available
    test = _call_ollama('Reply with just OK', max_tokens=10)
    if test is None:
        logger.info('Ollama not available — skipping LLM enhancement')
        return rule_based_map

    logger.info('LLM enhancement: %d unmatched parts to process', len(unmatched))

    # Get available datasheets
    from .part_datasheet_mapper import SHARED_KB_ORG
    datasheets = pg_db.query(
        "SELECT document_id, title, object_key, page_count FROM source_documents "
        "WHERE doc_kind = 'datasheet' AND object_key IS NOT NULL "
        "AND organisation_id IN (%s, %s) "
        "AND page_count <= 20 "
        "ORDER BY title",
        (org_id, SHARED_KB_ORG),
    )

    if not datasheets:
        logger.info('No datasheets in KB — skipping LLM enhancement')
        return rule_based_map

    # Build a compact list of available datasheets
    ds_list = '\n'.join(
        f'{i+1}. {d["title"]} ({d["page_count"] or "?"} pages)'
        for i, d in enumerate(datasheets)
    )

    enhanced = dict(rule_based_map)

    # Process unmatched parts in batches
    for item in unmatched[:20]:  # Limit to 20 to avoid long processing
        pn = item['part_number']
        desc = item.get('description', '')

        prompt = f"""I need to find the correct datasheet for this fire alarm product:

Part Number: {pn}
Description: {desc}

Available datasheets:
{ds_list}

Which datasheet number (1-{len(datasheets)}) is the PRIMARY datasheet for part {pn}?
Consider that:
- "S4098-0019" or "1-S4098-0019" covers TrueAlarm sensors and accessories (including remote LEDs like 2098-xxxx)
- "S4099-0005" or "3-S4099-0005" covers manual call points / pull stations (4099-xxxx)
- Panel datasheets like "4100ES CONTROL PANEL DATA SHEET" cover panel families
- A part's accessories may be in the main product's datasheet

Reply with ONLY the number (e.g., "7") or "NONE" if no datasheet matches."""

        response = _call_ollama(prompt, max_tokens=20)
        if not response:
            continue

        # Parse response — extract the first number
        import re
        match = re.search(r'\b(\d+)\b', response)
        if match:
            idx = int(match.group(1)) - 1
            if 0 <= idx < len(datasheets):
                ds = datasheets[idx]
                enhanced[pn] = {
                    'document_id': str(ds['document_id']),
                    'title': ds['title'],
                    'object_key': ds['object_key'],
                    'bucket': 'simplex-source-docs',
                    'block_count': 0,
                    'total_parts': 0,
                    'page_count': ds['page_count'] or 0,
                    'score': 5,  # Low score — LLM suggestion
                    'source': 'llm',
                }
                logger.info('LLM matched %s -> %s', pn, ds['title'])

    new_matches = len(enhanced) - len(rule_based_map)
    logger.info('LLM enhancement complete: %d new matches', new_matches)
    return enhanced
