from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path

from .db import Database
from .glm_ocr import ComboOCRServiceClient, MistralOCRClient
from .graph_builder import build_typed_evidence_graph, export_graphrag_byog
from .kb_corpus import build_corpus_plan
from .kb_ingest import ingest_kb_from_glm_ocr
from .specgen_import import CURATED_SPECGEN_FILES, import_specgen_corpus
from .vector_store import build_text_unit_faiss_index, build_visual_faiss_index
from .visual import create_snippet_for_chunk

logger = logging.getLogger(__name__)


def prepare_knowledge_base(
    db: Database,
    project_id: str,
    datasheet_root: str | Path,
    specgen_root: str | Path | None,
    output_dir: str | Path,
    pdf_limit: int | None = None,
    continue_on_error: bool = True,
    resume: bool = True,
) -> dict:
    run_id = f'run-{uuid.uuid4().hex[:8]}'
    run_start = time.time()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    if not db.query_one('SELECT id FROM projects WHERE id = ?', (project_id,)):
        db.upsert_project(project_id, project_id, 'SUPPLY_SUPERVISION')
    datasheet_root = Path(datasheet_root)
    corpus_plan = build_corpus_plan(datasheet_root)
    if pdf_limit is not None:
        corpus_plan = corpus_plan[:pdf_limit]
    state_path = out / 'kb_build_state.json'
    results_path = out / 'kb_documents.json'
    errors_path = out / 'kb_errors.json'
    existing_results = _load_json_list(results_path) if resume else []
    existing_errors = _load_json_list(errors_path) if resume else []
    completed_sources = {row['path'] for row in existing_results}

    # Prune stale errors: remove error entries for docs that later succeeded
    pruned_errors = [e for e in existing_errors if e.get('path') not in completed_sources]
    if len(pruned_errors) < len(existing_errors):
        logger.info('Pruned %d stale error entries (docs that later succeeded)', len(existing_errors) - len(pruned_errors))

    kb_results = list(existing_results)
    kb_errors = list(pruned_errors)
    _write_json(errors_path, kb_errors)

    # Primary: Mistral OCR-3 (fast, reliable, no timeouts)
    # Fallback: Combo OCR in batch mode (local DeepSeek + GLM hybrid)
    mistral_client = None
    try:
        mistral_client = MistralOCRClient()
        logger.info('Mistral OCR-3 enabled as primary OCR engine (model: %s)', mistral_client.model)
    except (ValueError, Exception) as exc:
        logger.warning('Mistral OCR not available (%s), using combo OCR only', exc)
    ocr_client = ComboOCRServiceClient(batch_mode=True)

    logger.info('KB build %s starting: %d total, %d completed, %d errors, %d remaining',
                run_id, len(corpus_plan), len(kb_results), len(kb_errors),
                len(corpus_plan) - len(kb_results))

    docs_this_run = 0
    errors_this_run = 0
    for idx, plan in enumerate(corpus_plan):
        if resume and plan.source_path in completed_sources:
            continue
        doc_start = time.time()
        logger.info('[%d/%d] Processing: %s', idx + 1, len(corpus_plan), plan.title)
        try:
            result = ingest_kb_from_glm_ocr(db, project_id, plan.source_path, title=plan.title, doc_kind=plan.doc_kind, ocr_client=ocr_client, mistral_client=mistral_client)
            doc_row = db.query_one('SELECT metadata_json FROM source_documents WHERE id = ?', (result['document_id'],))
            current_meta = json.loads(doc_row['metadata_json']) if doc_row and doc_row['metadata_json'] else {}
            current_meta['kb_corpus'] = plan.dict()
            db.execute('UPDATE source_documents SET metadata_json = ? WHERE id = ?', (json.dumps(current_meta, ensure_ascii=False, sort_keys=True), result['document_id']))
            item = {'path': plan.source_path, 'doc_kind': plan.doc_kind, 'family': plan.family, 'protocol_hint': plan.protocol_hint, **result}
            kb_results.append(item)
            completed_sources.add(plan.source_path)
            docs_this_run += 1
            elapsed = time.time() - doc_start
            logger.info('[%d/%d] OK: %s (%.1fs, %d chunks, %d facts)',
                        idx + 1, len(corpus_plan), plan.title, elapsed,
                        result.get('chunks', 0), result.get('facts', 0))
            _write_json(results_path, kb_results)
            _write_json(
                state_path,
                {
                    'project_id': project_id,
                    'run_id': run_id,
                    'completed_documents': len(kb_results),
                    'failed_documents': len(kb_errors),
                    'total_documents': len(corpus_plan),
                    'last_success_path': plan.source_path,
                    'heartbeat': time.strftime('%Y-%m-%dT%H:%M:%S'),
                },
            )
        except Exception as exc:
            elapsed = time.time() - doc_start
            errors_this_run += 1
            logger.warning('[%d/%d] FAILED: %s (%.1fs) — %s',
                           idx + 1, len(corpus_plan), plan.title, elapsed, exc)
            item = {
                'path': plan.source_path,
                'doc_kind': plan.doc_kind,
                'family': plan.family,
                'protocol_hint': plan.protocol_hint,
                'error': str(exc),
                'run_id': run_id,
                'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S'),
            }
            kb_errors.append(item)
            _write_json(errors_path, kb_errors)
            _write_json(
                state_path,
                {
                    'project_id': project_id,
                    'run_id': run_id,
                    'completed_documents': len(kb_results),
                    'failed_documents': len(kb_errors),
                    'total_documents': len(corpus_plan),
                    'last_error_path': plan.source_path,
                    'last_error': str(exc),
                    'heartbeat': time.strftime('%Y-%m-%dT%H:%M:%S'),
                },
            )
            if not continue_on_error:
                raise

    logger.info('KB build %s document phase complete: +%d ok, +%d failed (total: %d ok, %d failed, %d total) in %.0fs',
                run_id, docs_this_run, errors_this_run,
                len(kb_results), len(kb_errors), len(corpus_plan),
                time.time() - run_start)

    specgen_chunks = 0
    specgen_sources = []
    if specgen_root:
        imported = import_specgen_corpus(db, project_id, specgen_root, curated_only=True)
        specgen_chunks = len(imported)
        specgen_sources = [str(Path(specgen_root) / name) for name in CURATED_SPECGEN_FILES if (Path(specgen_root) / name).exists()]

    graph_summary = build_typed_evidence_graph(db, project_id)
    graphrag = export_graphrag_byog(db, project_id, out / 'graphrag')
    text_index = build_text_unit_faiss_index(db, project_id, out / 'faiss_text')
    visual_index = build_visual_faiss_index(db, project_id, out / 'faiss_visual')
    snippets = materialize_visual_snippets(db, project_id, out / 'snippets', limit=200)

    manifest = {
        'project_id': project_id,
        'documents_processed': len(kb_results),
        'corpus_plan_path': str(out / 'kb_corpus_plan.json'),
        'specgen_chunks': specgen_chunks,
        'specgen_sources': specgen_sources,
        'graph': graph_summary,
        'graphrag': graphrag,
        'text_index': text_index,
        'visual_index': visual_index,
        'snippets_materialized': snippets,
        'storage_summary': _storage_summary(db, project_id),
        'documents': kb_results,
        'errors': kb_errors,
    }
    (out / 'kb_corpus_plan.json').write_text(json.dumps([plan.dict() for plan in corpus_plan], ensure_ascii=False, indent=2), encoding='utf-8')
    (out / 'kb_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    _write_json(state_path, {
        'project_id': project_id,
        'run_id': run_id,
        'completed_documents': len(kb_results),
        'failed_documents': len(kb_errors),
        'total_documents': len(corpus_plan),
        'done': True,
        'heartbeat': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'elapsed_seconds': round(time.time() - run_start, 1),
    })
    return manifest


def _storage_summary(db: Database, project_id: str) -> dict:
    return {
        'source_documents': db.query_one('SELECT COUNT(*) AS c FROM source_documents WHERE project_id = ?', (project_id,))['c'],
        'source_pages': db.query_one('SELECT COUNT(*) AS c FROM source_pages p JOIN source_documents d ON d.id = p.document_id WHERE d.project_id = ?', (project_id,))['c'],
        'paragraphs': db.query_one('SELECT COUNT(*) AS c FROM paragraphs WHERE project_id = ?', (project_id,))['c'],
        'kb_chunks': db.query_one('SELECT COUNT(*) AS c FROM kb_chunks WHERE project_id = ?', (project_id,))['c'],
        'text_units': db.query_one('SELECT COUNT(*) AS c FROM text_units WHERE project_id = ?', (project_id,))['c'],
        'visual_evidence': db.query_one('SELECT COUNT(*) AS c FROM visual_evidence WHERE project_id = ?', (project_id,))['c'],
        'product_facts': db.query_one('SELECT COUNT(*) AS c FROM product_facts WHERE project_id = ?', (project_id,))['c'],
        'graph_nodes': db.query_one('SELECT COUNT(*) AS c FROM graph_nodes WHERE project_id = ?', (project_id,))['c'],
        'graph_edges': db.query_one('SELECT COUNT(*) AS c FROM graph_edges WHERE project_id = ?', (project_id,))['c'],
        'retrieval_indexes': db.query_one('SELECT COUNT(*) AS c FROM retrieval_indexes WHERE project_id = ?', (project_id,))['c'],
    }


def materialize_visual_snippets(db: Database, project_id: str, output_dir: str | Path, limit: int = 200) -> int:
    rows = db.query(
        'SELECT ve.id, ve.chunk_id, ve.snippet_path FROM visual_evidence ve WHERE ve.project_id = ? AND ve.chunk_id IS NOT NULL ORDER BY ve.id LIMIT ?',
        (project_id, limit),
    )
    count = 0
    for row in rows:
        if row['snippet_path']:
            continue
        try:
            snippet_path = create_snippet_for_chunk(db, row['chunk_id'], output_dir)
        except Exception:
            continue
        db.execute('UPDATE visual_evidence SET snippet_path = ? WHERE id = ?', (snippet_path, row['id']))
        count += 1
    return count


def _load_json_list(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
