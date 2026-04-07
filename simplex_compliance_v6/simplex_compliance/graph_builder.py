from __future__ import annotations

import csv
import json
from pathlib import Path

from .db import Database
from .models import GraphEdge, GraphNode
from .util import new_id, json_dumps, json_loads, slugify, ensure_dir


NODE_PART = 'PART_NUMBER'
NODE_PROTOCOL = 'PROTOCOL_FAMILY'
NODE_PANEL = 'PANEL_FAMILY'
NODE_STANDARD = 'STANDARD'
NODE_CAPABILITY = 'CAPABILITY'
NODE_ATOM = 'REQUIREMENT_ATOM'
NODE_OFFER = 'OFFER_TERM'
NODE_CHUNK = 'EVIDENCE_CHUNK'
NODE_OWNER = 'RESPONSIBILITY_OWNER'
NODE_TEXT_UNIT = 'TEXT_UNIT'
NODE_DOCUMENT = 'SOURCE_DOCUMENT'
NODE_VISUAL = 'VISUAL_EVIDENCE'


def build_typed_evidence_graph(db: Database, project_id: str) -> dict[str, int]:
    created_nodes = 0
    created_edges = 0
    project_node_id = _get_or_create_node(db, project_id, 'PROJECT', None, f'Project {project_id}', f'project:{project_id}', 'Project root node')
    created_nodes += 1

    for row in db.query('SELECT * FROM source_documents WHERE project_id = ?', (project_id,)):
        doc_id = _get_or_create_node(db, project_id, NODE_DOCUMENT, row['doc_kind'], row['title'], f'doc:{row["id"]}', row['source_path'])
        created_edges += _create_edge_if_missing(db, project_id, 'IN_PROJECT', project_node_id, doc_id, 'Source document belongs to project.')

    for row in db.query('SELECT * FROM product_facts WHERE project_id = ?', (project_id,)):
        part_id = _get_or_create_node(db, project_id, NODE_PART, None, row['part_number'], f'part:{row["part_number"]}', f'Simplex part number {row["part_number"]}')
        chunk_id = None
        if row['chunk_id']:
            chunk_id = _get_or_create_node(db, project_id, NODE_CHUNK, None, row['chunk_id'], f'chunk:{row["chunk_id"]}', 'Evidence text chunk')
            created_edges += _create_edge_if_missing(db, project_id, 'EVIDENCED_BY', part_id, chunk_id, 'Part number is evidenced by source chunk.')
            tu = db.query_one('SELECT id, document_id FROM text_units WHERE chunk_id = ? LIMIT 1', (row['chunk_id'],))
            if tu:
                text_unit_id = _get_or_create_node(db, project_id, NODE_TEXT_UNIT, None, tu['id'], f'text_unit:{tu["id"]}', 'Direct text unit')
                created_edges += _create_edge_if_missing(db, project_id, 'HAS_TEXT_UNIT', chunk_id, text_unit_id, 'Chunk has direct text unit.')
                doc_node_id = _get_or_create_node(db, project_id, NODE_DOCUMENT, None, tu['document_id'], f'doc:{tu["document_id"]}', 'Source document')
                created_edges += _create_edge_if_missing(db, project_id, 'FROM_DOCUMENT', text_unit_id, doc_node_id, 'Text unit originates from source document.')
        created_edges += _create_edge_if_missing(db, project_id, 'IN_PROJECT', project_node_id, part_id, 'Project uses or references this part number.')
        if row['fact_key'] == 'protocol_family':
            protocol_id = _get_or_create_node(db, project_id, NODE_PROTOCOL, None, row['fact_value'], f'protocol:{row["fact_value"]}', f'Protocol family {row["fact_value"]}')
            created_edges += _create_edge_if_missing(db, project_id, 'HAS_PROTOCOL', part_id, protocol_id, f'{row["part_number"]} uses protocol {row["fact_value"]}.')
        elif row['fact_key'] in {'compatible_panel', 'host_panel'}:
            panel_id = _get_or_create_node(db, project_id, NODE_PANEL, None, row['fact_value'], f'panel:{row["fact_value"]}', f'Panel family {row["fact_value"]}')
            edge_type = 'HOST_PANEL' if row['fact_key'] == 'host_panel' else 'COMPATIBLE_WITH_PANEL'
            created_edges += _create_edge_if_missing(db, project_id, edge_type, part_id, panel_id, f'{row["part_number"]} {edge_type.lower().replace("_", " ")} {row["fact_value"]}.')
        elif row['fact_key'] in {'requires_base', 'compatible_detector', 'compatible_accessory'}:
            related_part_id = _get_or_create_node(db, project_id, NODE_PART, None, row['fact_value'], f'part:{row["fact_value"]}', f'Simplex part number {row["fact_value"]}')
            edge_map = {
                'requires_base': 'REQUIRES_BASE',
                'compatible_detector': 'COMPATIBLE_WITH_DETECTOR',
                'compatible_accessory': 'COMPATIBLE_WITH_PART',
            }
            created_edges += _create_edge_if_missing(db, project_id, edge_map[row['fact_key']], part_id, related_part_id, f'{row["part_number"]} {row["fact_key"].replace("_", " ")} {row["fact_value"]}.')
        elif row['fact_key'] == 'standard':
            std_id = _get_or_create_node(db, project_id, NODE_STANDARD, None, row['fact_value'], f'std:{slugify(row["fact_value"])}', f'Standard {row["fact_value"]}')
            created_edges += _create_edge_if_missing(db, project_id, 'LISTED_TO', part_id, std_id, f'{row["part_number"]} is associated with standard {row["fact_value"]}.')
        else:
            cap_id = _get_or_create_node(db, project_id, NODE_CAPABILITY, row['fact_key'], f'{row["fact_key"]}:{row["fact_value"]}', f'cap:{row["fact_key"]}:{slugify(str(row["fact_value"]))}', f'Capability {row["fact_key"]}={row["fact_value"]}')
            created_edges += _create_edge_if_missing(db, project_id, 'HAS_CAPABILITY', part_id, cap_id, f'{row["part_number"]} has capability {row["fact_key"]}={row["fact_value"]}.')
    for row in db.query('SELECT * FROM requirement_atoms WHERE project_id = ?', (project_id,)):
        atom_id = _get_or_create_node(db, project_id, NODE_ATOM, row['axis_a'], row['text'][:120], f'atom:{row["id"]}', row['text'])
        owner_id = _get_or_create_node(db, project_id, NODE_OWNER, None, row['axis_c'], f'owner:{row["axis_c"]}', f'Responsibility owner {row["axis_c"]}')
        created_edges += _create_edge_if_missing(db, project_id, 'OWNED_BY', atom_id, owner_id, f'Requirement atom owner {row["axis_c"]}.')
        for std in json_loads(row['standards_json'], []) or []:
            std_id = _get_or_create_node(db, project_id, NODE_STANDARD, None, std, f'std:{slugify(std)}', f'Standard {std}')
            created_edges += _create_edge_if_missing(db, project_id, 'REQUIRES_STANDARD', atom_id, std_id, f'Requirement atom references standard {std}.')
    for row in db.query('SELECT * FROM offer_terms WHERE project_id = ?', (project_id,)):
        offer_id = _get_or_create_node(db, project_id, NODE_OFFER, row['term_type'], f'{row["subject"]}:{row["operator"]}', f'offer:{row["id"]}', row['notes'] or row['value_text'])
        created_edges += _create_edge_if_missing(db, project_id, 'IN_PROJECT', project_node_id, offer_id, 'Offer term associated with project.')
    for row in db.query('SELECT * FROM visual_evidence WHERE project_id = ?', (project_id,)):
        visual_id = _get_or_create_node(db, project_id, NODE_VISUAL, None, row['label'], f'visual:{row["id"]}', row['text'][:300])
        created_edges += _create_edge_if_missing(db, project_id, 'IN_PROJECT', project_node_id, visual_id, 'Visual evidence associated with project.')
        if row['chunk_id']:
            chunk_id = _get_or_create_node(db, project_id, NODE_CHUNK, None, row['chunk_id'], f'chunk:{row["chunk_id"]}', 'Evidence text chunk')
            created_edges += _create_edge_if_missing(db, project_id, 'VISUALIZES', visual_id, chunk_id, 'Visual evidence is linked to chunk.')
    return {'nodes': db.query_one('SELECT COUNT(*) AS c FROM graph_nodes WHERE project_id = ?', (project_id,))['c'], 'edges': db.query_one('SELECT COUNT(*) AS c FROM graph_edges WHERE project_id = ?', (project_id,))['c']}


def export_graphrag_byog(db: Database, project_id: str, output_dir: str | Path) -> dict[str, str]:
    out = ensure_dir(output_dir)
    nodes = db.query('SELECT * FROM graph_nodes WHERE project_id = ?', (project_id,))
    edges = db.query('SELECT * FROM graph_edges WHERE project_id = ?', (project_id,))
    text_units = db.query('SELECT * FROM text_units WHERE project_id = ?', (project_id,))
    entities_path = out / 'entities.csv'
    relationships_path = out / 'relationships.csv'
    text_units_path = out / 'text_units.csv'
    with entities_path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['id', 'title', 'type', 'description', 'text_unit_ids'])
        writer.writeheader()
        for row in nodes:
            writer.writerow({'id': row['id'], 'title': row['label'], 'type': row['node_type'], 'description': row['description'], 'text_unit_ids': '[]'})
    with relationships_path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['id', 'source', 'target', 'description', 'weight', 'text_unit_ids'])
        writer.writeheader()
        for row in edges:
            writer.writerow({'id': row['id'], 'source': row['src_node_id'], 'target': row['dst_node_id'], 'description': row['description'], 'weight': row['weight'], 'text_unit_ids': '[]'})
    with text_units_path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['id', 'text', 'document_ids'])
        writer.writeheader()
        for row in text_units:
            writer.writerow({'id': row['id'], 'text': row['text'], 'document_ids': json.dumps([row['document_id']])})
    manifest = out / 'README_BYOG.md'
    manifest.write_text(
        'These files implement a GraphRAG BYOG style export. Microsoft GraphRAG custom-graph workflows accept externally-created entities, relationships and text units. If you want parquet outputs, install pyarrow and convert these CSV files to parquet on your workstation.\n',
        encoding='utf-8',
    )
    return {'entities': str(entities_path), 'relationships': str(relationships_path), 'text_units': str(text_units_path), 'readme': str(manifest)}


def _get_or_create_node(db: Database, project_id: str, node_type: str, node_subtype: str | None, label: str, canonical_key: str, description: str) -> str:
    row = db.query_one('SELECT id FROM graph_nodes WHERE project_id = ? AND canonical_key = ?', (project_id, canonical_key))
    if row:
        return row['id']
    node = GraphNode(id=new_id('gn'), project_id=project_id, node_type=node_type, node_subtype=node_subtype, label=label, canonical_key=canonical_key, description=description)
    db.insert_record('graph_nodes', node)
    return node.id


def _create_edge_if_missing(db: Database, project_id: str, edge_type: str, src: str, dst: str, description: str) -> int:
    row = db.query_one('SELECT id FROM graph_edges WHERE project_id = ? AND edge_type = ? AND src_node_id = ? AND dst_node_id = ?', (project_id, edge_type, src, dst))
    if row:
        return 0
    edge = GraphEdge(id=new_id('ge'), project_id=project_id, edge_type=edge_type, src_node_id=src, dst_node_id=dst, description=description)
    db.insert_record('graph_edges', edge)
    return 1
