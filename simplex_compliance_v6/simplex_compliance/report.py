from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable


def write_json(data, path: str | Path) -> str:
    p = Path(path)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return str(p)


def write_markdown_report(run_summary: dict, path: str | Path) -> str:
    p = Path(path)
    lines = [f"# Compliance Run {run_summary['run_id']}", '']
    for para in run_summary['paragraphs']:
        lines.append(f"## Paragraph {para.get('paragraph_ref') or para['paragraph_id']}")
        lines.append('')
        lines.append(para['text'])
        lines.append('')
        lines.append(f"**Paragraph Verdict:** {para['paragraph_verdict']}")
        lines.append('')
        for atom in para['atoms']:
            lines.append(f"- **{atom['verdict']}** — {atom['statement']}")
        lines.append('')
    p.write_text('\n'.join(lines), encoding='utf-8')
    return str(p)
