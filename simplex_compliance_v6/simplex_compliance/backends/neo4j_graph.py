"""Neo4j graph backend for the three-graph architecture.

Three linked graphs:
  1. Requirement Graph (consultant spec side)
  2. Product & Capability Graph (Simplex solution side)
  3. Evidence & Provenance Graph (audit trail)
"""
from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

NEO4J_URI = os.getenv('SIMPLEX_NEO4J_URI', 'bolt://localhost:7689')
NEO4J_USER = os.getenv('SIMPLEX_NEO4J_USER', 'neo4j')
NEO4J_PASSWORD = os.getenv('SIMPLEX_NEO4J_PASSWORD', 'neo4j_secret')


class Neo4jGraph:
    """Neo4j graph backend for three-graph compliance architecture."""

    def __init__(self, uri: str | None = None, user: str | None = None, password: str | None = None):
        from neo4j import GraphDatabase
        self._driver = GraphDatabase.driver(
            uri or NEO4J_URI,
            auth=(user or NEO4J_USER, password or NEO4J_PASSWORD),
        )
        # Verify connectivity
        with self._driver.session() as s:
            s.run('RETURN 1').single()
        logger.info('Neo4j connected: %s', uri or NEO4J_URI)

    def close(self) -> None:
        self._driver.close()

    # =========================================================
    # Generic node/edge operations
    # =========================================================

    def merge_node(self, label: str, key_field: str, key_value: str, properties: dict[str, Any] | None = None) -> str:
        """Create or update a node. Returns the key_value."""
        props = properties or {}
        set_clause = ', '.join(f'n.{k} = ${k}' for k in props if k != key_field)
        query = f'MERGE (n:{label} {{{key_field}: ${key_field}}}) '
        if set_clause:
            query += f'ON CREATE SET {set_clause} ON MATCH SET {set_clause} '
        query += f'RETURN n.{key_field} AS key'
        params = {key_field: key_value, **props}
        with self._driver.session() as s:
            s.run(query, params).single()
        return key_value

    def merge_edge(self, src_label: str, src_key_field: str, src_key: str,
                   dst_label: str, dst_key_field: str, dst_key: str,
                   edge_type: str, properties: dict[str, Any] | None = None) -> None:
        """Create edge if not exists between two nodes."""
        props = properties or {}
        prop_clause = ''
        if props:
            prop_clause = ' ON CREATE SET ' + ', '.join(f'r.{k} = ${k}' for k in props)
        query = (
            f'MATCH (a:{src_label} {{{src_key_field}: $src_key}}) '
            f'MATCH (b:{dst_label} {{{dst_key_field}: $dst_key}}) '
            f'MERGE (a)-[r:{edge_type}]->(b){prop_clause}'
        )
        params = {'src_key': src_key, 'dst_key': dst_key, **props}
        with self._driver.session() as s:
            s.run(query, params)

    def query(self, cypher: str, params: dict[str, Any] | None = None) -> list[dict]:
        """Run arbitrary Cypher query and return results as dicts."""
        with self._driver.session() as s:
            result = s.run(cypher, params or {})
            return [dict(record) for record in result]

    # =========================================================
    # Domain 2: Product & Capability Graph builders
    # =========================================================

    def build_product_graph_from_facts(self, facts: list[dict], org_id: str) -> dict[str, int]:
        """Build the product & capability graph from product_facts rows."""
        nodes_created = 0
        edges_created = 0

        # Collect unique parts
        parts = {}
        for f in facts:
            pn = f['part_number']
            if pn not in parts:
                parts[pn] = {
                    'part_number': pn,
                    'product_family': f.get('product_family'),
                    'device_class': f.get('device_class'),
                    'org_id': org_id,
                }

        # Create PartNumber nodes
        for pn, props in parts.items():
            self.merge_node('PartNumber', 'part_number', pn, props)
            nodes_created += 1

        # Process facts into typed nodes and edges
        for f in facts:
            pn = f['part_number']
            fk = f['fact_key']
            fv = f['fact_value']
            ft = f['fact_type']

            if fk == 'protocol_family':
                self.merge_node('ProtocolFamily', 'key', fv, {'name': fv})
                self.merge_edge('PartNumber', 'part_number', pn, 'ProtocolFamily', 'key', fv, 'HAS_PROTOCOL')
                nodes_created += 1
                edges_created += 1

            elif fk in ('compatible_panel', 'host_panel'):
                self.merge_node('PanelFamily', 'key', fv, {'name': fv})
                edge = 'HOST_PANEL' if fk == 'host_panel' else 'COMPATIBLE_WITH_PANEL'
                self.merge_edge('PartNumber', 'part_number', pn, 'PanelFamily', 'key', fv, edge)
                nodes_created += 1
                edges_created += 1

            elif fk == 'standard':
                self.merge_node('Approval', 'key', fv, {'name': fv, 'standard': fv})
                self.merge_edge('PartNumber', 'part_number', pn, 'Approval', 'key', fv, 'LISTED_TO')
                nodes_created += 1
                edges_created += 1

            elif ft == 'CAPABILITY' or ft == 'FEATURE':
                cap_key = f'{fk}:{fv}'
                self.merge_node('Capability', 'key', cap_key, {'name': fk, 'value': fv})
                self.merge_edge('PartNumber', 'part_number', pn, 'Capability', 'key', cap_key, 'HAS_CAPABILITY')
                nodes_created += 1
                edges_created += 1

            elif ft == 'RELATIONSHIP':
                if fk in ('requires_base', 'compatible_detector', 'compatible_accessory'):
                    self.merge_node('PartNumber', 'part_number', fv, {'part_number': fv})
                    edge_map = {
                        'requires_base': 'REQUIRES_BASE',
                        'compatible_detector': 'COMPATIBLE_DETECTOR',
                        'compatible_accessory': 'COMPATIBLE_WITH',
                    }
                    self.merge_edge('PartNumber', 'part_number', pn, 'PartNumber', 'part_number', fv, edge_map[fk])
                    nodes_created += 1
                    edges_created += 1

            elif ft == 'NUMERIC':
                cap_key = f'numeric:{fk}:{fv}'
                self.merge_node('Capability', 'key', cap_key, {'name': fk, 'value': fv, 'unit': f.get('unit')})
                self.merge_edge('PartNumber', 'part_number', pn, 'Capability', 'key', cap_key, 'HAS_SPEC')
                nodes_created += 1
                edges_created += 1

        return {'nodes': nodes_created, 'edges': edges_created}

    # =========================================================
    # Domain 3: Evidence Graph builders
    # =========================================================

    def build_evidence_graph_from_docs(self, documents: list[dict], pages: list[dict], blocks: list[dict]) -> dict[str, int]:
        """Build the evidence provenance graph from PostgreSQL data."""
        nodes = 0
        edges = 0

        for doc in documents:
            doc_id = str(doc['document_id'])
            self.merge_node('SourceDocument', 'document_id', doc_id, {
                'title': str(doc.get('title', '')),
                'doc_kind': str(doc.get('doc_kind', '')),
                'trust_tier': str(doc.get('trust_tier', 'PRIMARY')),
            })
            nodes += 1

        for page in pages:
            page_id = str(page['page_id'])
            doc_id = str(page['document_id'])
            self.merge_node('Page', 'page_id', page_id, {
                'page_no': int(page.get('page_no', 0)),
                'document_id': doc_id,
            })
            self.merge_edge('SourceDocument', 'document_id', doc_id,
                          'Page', 'page_id', page_id, 'HAS_PAGE')
            nodes += 1
            edges += 1

        for block in blocks:
            block_id = str(block['block_id'])
            self.merge_node('Block', 'block_id', block_id, {
                'block_type': str(block.get('block_type', 'paragraph')),
                'text': str(block.get('text') or '')[:500],
                'has_part_number': bool(block.get('has_part_number', False)),
            })
            if block.get('page_id'):
                self.merge_edge('Page', 'page_id', str(block['page_id']),
                              'Block', 'block_id', block_id, 'HAS_BLOCK')
                edges += 1
            nodes += 1

        return {'nodes': nodes, 'edges': edges}

    def get_stats(self) -> dict[str, int]:
        """Get node and edge counts."""
        result = self.query('MATCH (n) RETURN count(n) AS nodes')
        nodes = result[0]['nodes'] if result else 0
        result = self.query('MATCH ()-[r]->() RETURN count(r) AS edges')
        edges = result[0]['edges'] if result else 0
        return {'nodes': nodes, 'edges': edges}
