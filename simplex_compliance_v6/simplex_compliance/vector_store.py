from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from .db import Database
from .models import RetrievalIndexRecord
from .util import ensure_dir, json_dumps, new_id

try:  # pragma: no cover - import guard
    import faiss
except Exception:  # pragma: no cover - import guard
    faiss = None


TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{1,}")


@dataclass
class RetrievalHit:
    item_id: str
    score: float
    text: str
    metadata: dict


class HashingTextEmbedder:
    def __init__(self, dimensions: int = 2048):
        self.dimensions = dimensions

    def encode_many(self, texts: Iterable[str]) -> np.ndarray:
        rows = [self.encode_one(text) for text in texts]
        if not rows:
            return np.zeros((0, self.dimensions), dtype=np.float32)
        return np.vstack(rows).astype(np.float32)

    def encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dimensions, dtype=np.float32)
        for token in TOKEN_RE.findall((text or '').lower()):
            digest = hashlib.blake2b(token.encode('utf-8'), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], 'little') % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[bucket] += sign
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec /= norm
        return vec


class FaissTextIndex:
    def __init__(self, index, metadata: list[dict], index_path: Path, meta_path: Path, backend: str):
        self.index = index
        self.metadata = metadata
        self.index_path = index_path
        self.meta_path = meta_path
        self.backend = backend

    @classmethod
    def load(cls, base_path: str | Path) -> 'FaissTextIndex':
        if faiss is None:
            raise RuntimeError('faiss is required to load retrieval indexes')
        base = Path(base_path)
        index = faiss.read_index(str(base / 'index.faiss'))
        metadata = json.loads((base / 'metadata.json').read_text(encoding='utf-8'))
        manifest = json.loads((base / 'manifest.json').read_text(encoding='utf-8'))
        return cls(index=index, metadata=metadata, index_path=base / 'index.faiss', meta_path=base / 'metadata.json', backend=manifest.get('backend', 'hashing-faiss'))

    def search(self, query: str, top_k: int = 5, embedder: HashingTextEmbedder | None = None) -> list[RetrievalHit]:
        if faiss is None:
            raise RuntimeError('faiss is required to search retrieval indexes')
        embedder = embedder or HashingTextEmbedder()
        vector = embedder.encode_one(query).reshape(1, -1).astype(np.float32)
        scores, idxs = self.index.search(vector, top_k)
        hits: list[RetrievalHit] = []
        for score, idx in zip(scores[0], idxs[0]):
            if idx < 0 or idx >= len(self.metadata):
                continue
            meta = self.metadata[idx]
            hits.append(RetrievalHit(item_id=meta['id'], score=float(score), text=meta['text'], metadata=meta))
        return hits


def build_faiss_index(records: list[dict], output_dir: str | Path, backend: str = 'hashing-faiss', dimensions: int = 2048) -> dict[str, str | int]:
    if faiss is None:
        raise RuntimeError('faiss-cpu is required to build retrieval indexes')
    out = ensure_dir(output_dir)
    embedder = HashingTextEmbedder(dimensions=dimensions)
    vectors = embedder.encode_many(record['text'] for record in records)
    index = faiss.IndexFlatIP(dimensions)
    if len(records):
        index.add(vectors)
    index_path = out / 'index.faiss'
    meta_path = out / 'metadata.json'
    manifest_path = out / 'manifest.json'
    faiss.write_index(index, str(index_path))
    meta_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest_path.write_text(json.dumps({'backend': backend, 'dimensions': dimensions, 'item_count': len(records)}, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'index_path': str(index_path), 'metadata_path': str(meta_path), 'manifest_path': str(manifest_path), 'item_count': len(records), 'backend': backend}


def build_text_unit_faiss_index(db: Database, project_id: str, output_dir: str | Path, unit_kinds: tuple[str, ...] = ('kb_chunk', 'specgen_chunk')) -> dict[str, str | int]:
    placeholders = ','.join('?' for _ in unit_kinds)
    rows = db.query(
        f'SELECT * FROM text_units WHERE project_id = ? AND unit_kind IN ({placeholders}) ORDER BY id',
        (project_id, *unit_kinds),
    )
    records = [
        {
            'id': row['id'],
            'text': row['text'],
            'project_id': row['project_id'],
            'document_id': row['document_id'],
            'page_id': row['page_id'],
            'chunk_id': row['chunk_id'],
            'paragraph_id': row['paragraph_id'],
            'unit_kind': row['unit_kind'],
            'metadata': json.loads(row['metadata_json'] or '{}'),
        }
        for row in rows
    ]
    result = build_faiss_index(records, output_dir=output_dir)
    db.insert_record(
        'retrieval_indexes',
        RetrievalIndexRecord(
            id=new_id('idx'),
            project_id=project_id,
            index_kind='faiss_text',
            backend=str(result['backend']),
            index_path=str(Path(output_dir) / 'index.faiss'),
            item_count=int(result['item_count']),
            metadata_json=json_dumps({'manifest_path': result['manifest_path'], 'metadata_path': result['metadata_path'], 'unit_kinds': list(unit_kinds)}),
        ),
    )
    return result


def build_visual_faiss_index(db: Database, project_id: str, output_dir: str | Path) -> dict[str, str | int]:
    rows = db.query('SELECT * FROM visual_evidence WHERE project_id = ? ORDER BY id', (project_id,))
    records = [
        {
            'id': row['id'],
            'text': f"{row['label']} {row['text']}".strip(),
            'project_id': row['project_id'],
            'document_id': row['document_id'],
            'page_id': row['page_id'],
            'chunk_id': row['chunk_id'],
            'image_path': row['image_path'],
            'snippet_path': row['snippet_path'],
            'metadata': json.loads(row['metadata_json'] or '{}'),
        }
        for row in rows
    ]
    result = build_faiss_index(records, output_dir=output_dir)
    db.insert_record(
        'retrieval_indexes',
        RetrievalIndexRecord(
            id=new_id('idx'),
            project_id=project_id,
            index_kind='faiss_visual',
            backend=str(result['backend']),
            index_path=str(Path(output_dir) / 'index.faiss'),
            item_count=int(result['item_count']),
            metadata_json=json_dumps({'manifest_path': result['manifest_path'], 'metadata_path': result['metadata_path']}),
        ),
    )
    return result
