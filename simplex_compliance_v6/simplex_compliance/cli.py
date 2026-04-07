from __future__ import annotations

import argparse
from pathlib import Path

from .db import Database
from .evaluate import evaluate_project
from .glm_ocr import ingest_glm_ocr_output
from .graph_builder import build_typed_evidence_graph, export_graphrag_byog
from .kb_ingest import ingest_kb_from_glm_ocr, import_topological_anchors
from .kb_pipeline import prepare_knowledge_base
from .offers import extract_offer_terms
from .qboq import ingest_qboq
from .report import write_json, write_markdown_report
from .retrieval import retrieve_evidence_packet
from .specgen_import import import_specgen_corpus


def main() -> None:
    parser = argparse.ArgumentParser(description='Simplex Compliance v6')
    parser.add_argument('--db', default='simplex_compliance.db')
    sub = parser.add_subparsers(dest='cmd', required=True)

    init_p = sub.add_parser('init-project')
    init_p.add_argument('project_id')
    init_p.add_argument('name')
    init_p.add_argument('--scope-mode', default=None)

    ingest_p = sub.add_parser('ingest-spec')
    ingest_p.add_argument('project_id')
    ingest_p.add_argument('ocr_path')

    offer_p = sub.add_parser('ingest-offer')
    offer_p.add_argument('project_id')
    offer_p.add_argument('ocr_path')

    qboq_p = sub.add_parser('ingest-qboq')
    qboq_p.add_argument('project_id')
    qboq_p.add_argument('qboq_path')

    kb_p = sub.add_parser('ingest-kb')
    kb_p.add_argument('project_id')
    kb_p.add_argument('ocr_path')
    kb_p.add_argument('--doc-kind', default='datasheet')

    prep_kb = sub.add_parser('prepare-kb')
    prep_kb.add_argument('project_id')
    prep_kb.add_argument('datasheet_root')
    prep_kb.add_argument('--specgen-root', default=None)
    prep_kb.add_argument('--output-dir', default='kb_outputs')
    prep_kb.add_argument('--pdf-limit', type=int, default=None)
    prep_kb.add_argument('--stop-on-error', action='store_true')
    prep_kb.add_argument('--no-resume', action='store_true')

    sg_p = sub.add_parser('import-specgen')
    sg_p.add_argument('project_id')
    sg_p.add_argument('repo_path')

    graph_p = sub.add_parser('build-graph')
    graph_p.add_argument('project_id')

    export_p = sub.add_parser('export-graphrag')
    export_p.add_argument('project_id')
    export_p.add_argument('output_dir')

    eval_p = sub.add_parser('evaluate')
    eval_p.add_argument('project_id')
    eval_p.add_argument('--output-dir', default='outputs')

    ret_p = sub.add_parser('retrieve')
    ret_p.add_argument('project_id')
    ret_p.add_argument('query')
    ret_p.add_argument('--top-k', type=int, default=5)

    args = parser.parse_args()
    db = Database(args.db)
    db.init_schema()

    if args.cmd == 'init-project':
        db.upsert_project(args.project_id, args.name, args.scope_mode)
        print(f'Initialized project {args.project_id}')
    elif args.cmd == 'ingest-spec':
        print(ingest_glm_ocr_output(db, args.project_id, args.ocr_path, doc_kind='project_spec'))
    elif args.cmd == 'ingest-offer':
        print(ingest_glm_ocr_output(db, args.project_id, args.ocr_path, doc_kind='offer'))
        print(f'Extracted {len(extract_offer_terms(db, args.project_id))} offer terms')
    elif args.cmd == 'ingest-qboq':
        print(f'Inserted {len(ingest_qboq(db, args.project_id, args.qboq_path))} QBOQ rows')
    elif args.cmd == 'ingest-kb':
        print(ingest_kb_from_glm_ocr(db, args.project_id, args.ocr_path, doc_kind=args.doc_kind))
    elif args.cmd == 'prepare-kb':
        print(
            prepare_knowledge_base(
                db,
                args.project_id,
                args.datasheet_root,
                args.specgen_root,
                args.output_dir,
                pdf_limit=args.pdf_limit,
                continue_on_error=not args.stop_on_error,
                resume=not args.no_resume,
            )
        )
    elif args.cmd == 'import-specgen':
        print(f'Imported {len(import_specgen_corpus(db, args.project_id, args.repo_path))} specgen chunks')
    elif args.cmd == 'build-graph':
        print(build_typed_evidence_graph(db, args.project_id))
    elif args.cmd == 'export-graphrag':
        print(export_graphrag_byog(db, args.project_id, args.output_dir))
    elif args.cmd == 'evaluate':
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        summary = evaluate_project(db, args.project_id, out_dir)
        json_path = write_json(summary, out_dir / f'{args.project_id}_run.json')
        md_path = write_markdown_report(summary, out_dir / f'{args.project_id}_run.md')
        print({'json': json_path, 'markdown': md_path})
    elif args.cmd == 'retrieve':
        print(retrieve_evidence_packet(db, args.project_id, args.query, top_k=args.top_k))


if __name__ == '__main__':
    main()
