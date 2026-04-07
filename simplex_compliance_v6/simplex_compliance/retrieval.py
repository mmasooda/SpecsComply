from __future__ import annotations

from pathlib import Path

from .db import Database
from .vector_store import FaissTextIndex


def retrieve_evidence_packet(db: Database, project_id: str, query: str, top_k: int = 5) -> dict:
    text_hits = _search_index(db, project_id, 'faiss_text', query, top_k=top_k)
    visual_hits = _search_index(db, project_id, 'faiss_visual', query, top_k=max(3, min(top_k, 8)))
    graph_neighbors = _collect_graph_neighbors(db, project_id, text_hits, visual_hits)
    return {
        'project_id': project_id,
        'query': query,
        'text_hits': [_enrich_hit(db, hit, source='text') for hit in text_hits],
        'visual_hits': [_enrich_hit(db, hit, source='visual') for hit in visual_hits],
        'graph_neighbors': graph_neighbors,
    }


def _search_index(db: Database, project_id: str, index_kind: str, query: str, top_k: int) -> list[dict]:
    row = db.query_one(
        'SELECT * FROM retrieval_indexes WHERE project_id = ? AND index_kind = ? ORDER BY id DESC LIMIT 1',
        (project_id, index_kind),
    )
    if not row:
        return []
    index_dir = Path(row['index_path']).parent
    if not index_dir.exists():
        return []
    index = FaissTextIndex.load(index_dir)
    hits = []
    for hit in index.search(query, top_k=top_k):
        hits.append(
            {
                'id': hit.item_id,
                'score': hit.score,
                'text': hit.text,
                'metadata': hit.metadata,
                'index_kind': index_kind,
            }
        )
    return hits


def _enrich_hit(db: Database, hit: dict, source: str) -> dict:
    meta = dict(hit.get('metadata') or {})
    chunk_id = meta.get('chunk_id')
    document_id = meta.get('document_id')
    page_id = meta.get('page_id')

    chunk = db.query_one('SELECT * FROM kb_chunks WHERE id = ?', (chunk_id,)) if chunk_id else None
    page = db.query_one('SELECT * FROM source_pages WHERE id = ?', (page_id,)) if page_id else None
    doc = db.query_one('SELECT * FROM source_documents WHERE id = ?', (document_id,)) if document_id else None
    facts = []
    if chunk_id:
        for row in db.query('SELECT part_number, fact_key, fact_value, unit FROM product_facts WHERE chunk_id = ? ORDER BY part_number, fact_key LIMIT 10', (chunk_id,)):
            facts.append(dict(row))
    visual = None
    if source == 'visual':
        visual = db.query_one('SELECT * FROM visual_evidence WHERE id = ?', (hit['id'],))
    elif chunk_id:
        visual = db.query_one('SELECT * FROM visual_evidence WHERE chunk_id = ? ORDER BY id LIMIT 1', (chunk_id,))

    return {
        'id': hit['id'],
        'score': hit['score'],
        'index_kind': hit['index_kind'],
        'text': hit['text'],
        'document': {
            'id': document_id,
            'title': doc['title'] if doc else None,
            'doc_kind': doc['doc_kind'] if doc else None,
            'source_path': doc['source_path'] if doc else None,
        },
        'page': {
            'id': page_id,
            'page_no': page['page_no'] if page else None,
            'image_path': page['image_path'] if page else None,
        },
        'chunk': {
            'id': chunk_id,
            'heading': chunk['heading'] if chunk else None,
            'chunk_type': chunk['chunk_type'] if chunk else None,
            'bbox_json': chunk['bbox_json'] if chunk else None,
        },
        'visual': {
            'id': visual['id'] if visual else None,
            'label': visual['label'] if visual else None,
            'image_path': visual['image_path'] if visual else None,
            'snippet_path': visual['snippet_path'] if visual else None,
            'bbox_norm_json': visual['bbox_norm_json'] if visual else None,
        },
        'facts': facts,
    }


def _collect_graph_neighbors(db: Database, project_id: str, text_hits: list[dict], visual_hits: list[dict]) -> list[dict]:
    keys = set()
    for hit in text_hits + visual_hits:
        meta = hit.get('metadata') or {}
        if meta.get('chunk_id'):
            keys.add(f'chunk:{meta["chunk_id"]}')
        if meta.get('document_id'):
            keys.add(f'doc:{meta["document_id"]}')
    if not keys:
        return []
    nodes = db.query(
        f"SELECT * FROM graph_nodes WHERE project_id = ? AND canonical_key IN ({','.join('?' for _ in keys)})",
        (project_id, *sorted(keys)),
    )
    out = []
    for node in nodes:
        edges = db.query(
            """
            SELECT e.edge_type, s.label AS src_label, d.label AS dst_label
            FROM graph_edges e
            JOIN graph_nodes s ON s.id = e.src_node_id
            JOIN graph_nodes d ON d.id = e.dst_node_id
            WHERE e.project_id = ? AND (e.src_node_id = ? OR e.dst_node_id = ?)
            ORDER BY e.id
            LIMIT 12
            """,
            (project_id, node['id'], node['id']),
        )
        out.append(
            {
                'node_id': node['id'],
                'node_type': node['node_type'],
                'label': node['label'],
                'canonical_key': node['canonical_key'],
                'neighbors': [dict(edge) for edge in edges],
            }
        )
    return out
