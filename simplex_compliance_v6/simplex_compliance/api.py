from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from .db import Database
from .evaluate import evaluate_project
from .glm_ocr import ingest_glm_ocr_output
from .kb_ingest import ingest_kb_from_glm_ocr, import_topological_anchors
from .kb_pipeline import prepare_knowledge_base
from .offers import extract_offer_terms
from .qboq import ingest_qboq
from .graph_builder import build_typed_evidence_graph, export_graphrag_byog
from .retrieval import retrieve_evidence_packet


def create_app(db_path: str = 'simplex_compliance.db') -> FastAPI:
    app = FastAPI(title='Simplex Compliance v6')

    def _db() -> Database:
        db = Database(db_path)
        db.init_schema()
        return db

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    @app.post('/projects/{project_id}/init')
    def init_project(project_id: str, name: str, scope_mode: str | None = None):
        db = _db()
        db.upsert_project(project_id, name, scope_mode)
        return {'project_id': project_id, 'name': name, 'scope_mode': scope_mode}

    @app.post('/projects/{project_id}/ingest/spec')
    def ingest_spec(project_id: str, ocr_path: str):
        db = _db()
        document_id = ingest_glm_ocr_output(db, project_id, ocr_path, doc_kind='project_spec')
        return {'document_id': document_id}

    @app.post('/projects/{project_id}/ingest/offer')
    def ingest_offer(project_id: str, ocr_path: str):
        db = _db()
        document_id = ingest_glm_ocr_output(db, project_id, ocr_path, doc_kind='offer')
        extracted = extract_offer_terms(db, project_id)
        return {'document_id': document_id, 'extracted': len(extracted)}

    @app.post('/projects/{project_id}/ingest/qboq')
    def ingest_qboq_api(project_id: str, qboq_path: str):
        db = _db()
        ids = ingest_qboq(db, project_id, qboq_path)
        return {'items': len(ids)}

    @app.post('/projects/{project_id}/ingest/kb')
    def ingest_kb_api(project_id: str, ocr_path: str, doc_kind: str = 'datasheet'):
        db = _db()
        return ingest_kb_from_glm_ocr(db, project_id, ocr_path, doc_kind=doc_kind)

    @app.post('/projects/{project_id}/prepare-kb')
    def prepare_kb_api(project_id: str, datasheet_root: str, specgen_root: str | None = None, output_dir: str = 'kb_outputs', pdf_limit: int | None = None):
        db = _db()
        return prepare_knowledge_base(db, project_id, datasheet_root, specgen_root, output_dir, pdf_limit=pdf_limit)

    @app.post('/projects/{project_id}/build-graph')
    def build_graph_api(project_id: str):
        db = _db()
        return build_typed_evidence_graph(db, project_id)

    @app.post('/projects/{project_id}/export-graphrag')
    def export_graphrag_api(project_id: str, output_dir: str):
        db = _db()
        return export_graphrag_byog(db, project_id, output_dir)

    @app.post('/projects/{project_id}/evaluate')
    def evaluate_api(project_id: str):
        db = _db()
        return evaluate_project(db, project_id)

    @app.get('/projects/{project_id}/retrieve')
    def retrieve_api(project_id: str, query: str, top_k: int = 5):
        db = _db()
        return retrieve_evidence_packet(db, project_id, query, top_k=top_k)

    return app
