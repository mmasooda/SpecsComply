from __future__ import annotations

from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from .db import Database
from .util import ensure_dir, json_loads, wrap_lines, slugify


def create_snippet_for_chunk(db: Database, chunk_id: str, output_dir: str | Path) -> str:
    out = ensure_dir(output_dir)
    row = db.query_one('SELECT c.*, p.image_path, p.width, p.height FROM kb_chunks c JOIN source_pages p ON p.id = c.page_id WHERE c.id = ?', (chunk_id,))
    if not row:
        raise KeyError(chunk_id)
    bbox = json_loads(row['bbox_json'], None)
    filename = out / f'{slugify(chunk_id)}.png'
    if row['image_path'] and bbox and Path(row['image_path']).exists():
        _crop_with_bbox(Path(row['image_path']), bbox, filename)
    else:
        _render_text_image(row['text'], filename, title=row['heading'] or row['chunk_type'])
    return str(filename)


def create_visual_certificate_markdown(rows: Iterable[dict], output_path: str | Path) -> str:
    output_path = Path(output_path)
    lines = ['# Visual Compliance Certificate', '']
    for row in rows:
        lines.append(f"## {row.get('paragraph_ref') or row.get('paragraph_id')}")
        lines.append('')
        lines.append('**Requirement**')
        lines.append('')
        lines.append(row['requirement'])
        lines.append('')
        lines.append(f"**Verdict:** {row['verdict']}")
        if row.get('statement'):
            lines.append('')
            lines.append(row['statement'])
        if row.get('snippet_path'):
            lines.append('')
            lines.append(f"![snippet]({row['snippet_path']})")
        lines.append('')
    output_path.write_text('\n'.join(lines), encoding='utf-8')
    return str(output_path)


def _crop_with_bbox(image_path: Path, bbox_norm: list[float], output_path: Path):
    img = Image.open(image_path).convert('RGB')
    w, h = img.size
    left = max(0, int(bbox_norm[0] * w))
    top = max(0, int(bbox_norm[1] * h))
    right = min(w, int(bbox_norm[2] * w))
    bottom = min(h, int(bbox_norm[3] * h))
    pad_x = int(w * 0.02)
    pad_y = int(h * 0.02)
    crop = img.crop((max(0, left - pad_x), max(0, top - pad_y), min(w, right + pad_x), min(h, bottom + pad_y)))
    draw = ImageDraw.Draw(crop)
    draw.rectangle((pad_x, pad_y, min(crop.size[0]-1, right-left+pad_x), min(crop.size[1]-1, bottom-top+pad_y)), outline='red', width=3)
    crop.save(output_path)


def _render_text_image(text: str, output_path: Path, title: str = 'Snippet'):
    width, height = 1200, 500
    img = Image.new('RGB', (width, height), 'white')
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    draw.text((20, 20), title, fill='black', font=font)
    y = 60
    for line in wrap_lines(text, width=110):
        draw.text((20, y), line, fill='black', font=font)
        y += 16
        if y > height - 30:
            break
    img.save(output_path)
