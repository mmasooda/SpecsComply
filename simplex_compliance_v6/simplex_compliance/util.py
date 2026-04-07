from __future__ import annotations

import hashlib
import json
import math
import os
import re
import textwrap
import uuid
from pathlib import Path
from typing import Iterable, Sequence


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(65536), b''):
            h.update(block)
    return h.hexdigest()


def token_estimate(text: str) -> int:
    words = re.findall(r"\S+", text)
    return max(1, math.ceil(len(words) * 1.25))


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", (text or '').strip())


def split_sentences(text: str) -> list[str]:
    text = normalize_space(text)
    if not text:
        return []
    parts = re.split(r"(?<=[\.;:!?])\s+(?=[A-Z0-9\[])", text)
    return [p.strip() for p in parts if p.strip()]


def json_dumps(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def json_loads(raw: str | None, default=None):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def slugify(text: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower())
    return text.strip('-') or 'item'


def wrap_lines(text: str, width: int = 72) -> list[str]:
    lines: list[str] = []
    for paragraph in (text or '').splitlines() or ['']:
        wrapped = textwrap.wrap(paragraph, width=width) or ['']
        lines.extend(wrapped)
    return lines


def ensure_dir(path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def uniq(seq: Sequence[str]) -> list[str]:
    seen = set()
    out: list[str] = []
    for item in seq:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def key_intersection_score(text: str, keywords: Iterable[str]) -> int:
    lowered = (text or '').lower()
    score = 0
    for kw in keywords:
        kw = kw.lower().strip()
        if kw and kw in lowered:
            score += 1
    return score
