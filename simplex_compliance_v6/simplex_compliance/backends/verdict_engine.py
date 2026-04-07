"""Verdict engine: tiered evidence retrieval + compliance verdicting.

FIXES from user feedback (2026-04-05):
  1. Use locked_panel_family from BOQ, not random first match from KB
  2. Match standards_refs from atoms against product_facts properly
  3. Aggregate atoms to paragraph level (no duplicate paragraphs in output)
  4. Excel output format: paragraph left, comment right, once per paragraph

Evidence retrieval order (chatgptspecs.txt Section E):
  1. Selected BOM / part numbers (with locked panel/protocol context)
  2. Direct part-number evidence (product_facts for BOQ parts)
  3. Standards matching (atoms standards_refs → product_facts standard facts)
  4. Neo4j graph traversal (family-level capabilities)

Verdict classes (chatgptspecs.txt Section F):
  COMPLY, PARTIAL_CONDITIONAL, NOT_COMPLY,
  BY_OTHERS_OUT_OF_SCOPE, NOT_APPLICABLE, INSUFFICIENT_EVIDENCE
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field

from .scope_router import ScopeDecision, route_atom

logger = logging.getLogger(__name__)


@dataclass
class EvidenceItem:
    source: str
    trust_tier: str
    fact_key: str
    fact_value: str
    document_id: str | None = None
    page_id: str | None = None
    page_no: int | None = None
    block_id: str | None = None
    text_excerpt: str | None = None


@dataclass
class VerdictResult:
    verdict: str
    statement: str
    confidence: float
    evidence: list[EvidenceItem] = field(default_factory=list)
    scope_decision: ScopeDecision | None = None


class VerdictEngine:
    def __init__(self, pg_db, neo4j_graph=None):
        self.pg = pg_db
        self.neo4j = neo4j_graph

    def evaluate_project(self, project_id: str, org_id: str) -> dict:
        """Run full compliance evaluation. Returns paragraph-level aggregated results."""
        project = self.pg.query_one('SELECT * FROM projects WHERE project_id = %s', (project_id,))
        if not project:
            raise ValueError(f'Project not found: {project_id}')

        scope_of_work = project['scope_of_work'] or 'SCOPE_1'
        locked_panel = project.get('locked_panel_family')
        locked_protocol = project.get('locked_protocol')
        logger.info('Evaluating project %s: scope=%s, panel=%s, protocol=%s',
                     project_id, scope_of_work, locked_panel, locked_protocol)

        run_id = str(uuid.uuid4())
        self.pg.execute(
            'INSERT INTO verdict_runs (run_id, project_id, organisation_id, scope_of_work, status) '
            'VALUES (%s, %s, %s, %s, %s)',
            (run_id, project_id, org_id, scope_of_work, 'running'),
        )

        # Get all atoms grouped by paragraph
        atoms = self.pg.query(
            'SELECT ca.*, sp.text AS paragraph_text, sp.paragraph_ref, sp.paragraph_id AS para_id, sp.sort_key '
            'FROM clause_atoms ca '
            'JOIN spec_paragraphs sp ON sp.paragraph_id = ca.paragraph_id '
            'WHERE ca.project_id = %s ORDER BY sp.sort_key, ca.ordinal',
            (project_id,),
        )

        # Get BOM parts (the ACTUAL offered parts)
        bom_items = self.pg.query('SELECT * FROM boq_items WHERE project_id = %s', (project_id,))
        bom_parts = {item['part_number'] for item in bom_items}
        bom_descriptions = {item['part_number']: item['description'] for item in bom_items}

        # Build facts cache for BOM parts (query once, not per atom)
        bom_facts = {}
        if bom_parts:
            placeholders = ','.join(['%s'] * len(bom_parts))
            facts_rows = self.pg.query(
                f'SELECT * FROM product_facts WHERE part_number IN ({placeholders}) AND organisation_id = %s',
                (*bom_parts, org_id),
            )
            for f in facts_rows:
                bom_facts.setdefault(f['part_number'], []).append(f)

        # Build KB-wide standards cache
        all_standards = self.pg.query(
            "SELECT DISTINCT part_number, fact_value FROM product_facts "
            "WHERE fact_key = 'standard' AND organisation_id = %s",
            (org_id,),
        )
        standard_to_parts = {}
        for s in all_standards:
            standard_to_parts.setdefault(s['fact_value'].upper().strip(), set()).add(s['part_number'])

        offer_terms = self.pg.query('SELECT * FROM offer_terms WHERE project_id = %s', (project_id,))

        context = {
            'scope_of_work': scope_of_work,
            'locked_panel': locked_panel,
            'locked_protocol': locked_protocol,
            'bom_parts': bom_parts,
            'bom_descriptions': bom_descriptions,
            'bom_facts': bom_facts,
            'standard_to_parts': standard_to_parts,
            'offer_terms': offer_terms,
            'org_id': org_id,
        }

        # Evaluate each atom
        counts = {v: 0 for v in ['COMPLY', 'PARTIAL_CONDITIONAL', 'NOT_COMPLY',
                                  'BY_OTHERS_OUT_OF_SCOPE', 'NOT_APPLICABLE', 'INSUFFICIENT_EVIDENCE']}

        for atom in atoms:
            result = self._evaluate_atom(atom, context)
            counts[result.verdict] = counts.get(result.verdict, 0) + 1

            self.pg.execute(
                'INSERT INTO verdict_records (verdict_id, run_id, project_id, organisation_id, '
                'paragraph_id, atom_id, verdict, statement, confidence, evidence, scope_decision, '
                'review_status) '
                'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s)',
                (str(uuid.uuid4()), run_id, project_id, org_id,
                 atom['paragraph_id'], atom['atom_id'],
                 result.verdict, result.statement, result.confidence,
                 json.dumps([_evidence_to_dict(e) for e in result.evidence]),
                 json.dumps({
                     'in_scope': result.scope_decision.in_scope if result.scope_decision else True,
                     'responsible_party': result.scope_decision.responsible_party if result.scope_decision else 'Simplex',
                     'note': result.scope_decision.note if result.scope_decision else '',
                 }),
                 _review_status(result)),
            )

        total = sum(counts.values())
        self.pg.execute(
            'UPDATE verdict_runs SET status = %s, total_atoms = %s, '
            'comply_count = %s, partial_count = %s, not_comply_count = %s, '
            'by_others_count = %s, insufficient_count = %s, not_applicable_count = %s, '
            'completed_at = NOW() WHERE run_id = %s',
            ('completed', total,
             counts['COMPLY'], counts['PARTIAL_CONDITIONAL'], counts['NOT_COMPLY'],
             counts['BY_OTHERS_OUT_OF_SCOPE'], counts['INSUFFICIENT_EVIDENCE'],
             counts['NOT_APPLICABLE'], run_id),
        )

        logger.info('Evaluation complete: %d atoms → %s', total, dict(counts))
        return {'run_id': run_id, 'project_id': project_id, 'scope_of_work': scope_of_work,
                'total_atoms': total, **counts}

    def _evaluate_atom(self, atom: dict, ctx: dict) -> VerdictResult:
        text = atom['text']
        text_lower = text.lower()

        # Step 1: Scope routing (deterministic, before any reasoning)
        scope = route_atom(atom, ctx['scope_of_work'])
        if not scope.in_scope:
            return VerdictResult(verdict='BY_OTHERS_OUT_OF_SCOPE', statement=scope.note,
                                confidence=0.99, scope_decision=scope)

        # Step 2: Service atoms (warranty, training, documentation)
        axis_a = atom.get('axis_a', '')
        if axis_a in ('WARRANTY_MAINTENANCE_SLA', 'DOCUMENTATION_SUBMITTALS_TRAINING'):
            return self._evaluate_service_atom(atom, ctx, scope)

        # Step 3: Standards matching — check if our KB proves the required standards
        standards_refs = atom.get('standards_refs') or []
        if isinstance(standards_refs, str):
            try:
                standards_refs = json.loads(standards_refs)
            except (json.JSONDecodeError, TypeError):
                standards_refs = []

        evidence = []

        # 3a: Match atom's standards against KB
        for std in standards_refs:
            std_upper = std.upper().strip()
            if std_upper in ctx['standard_to_parts']:
                matching_parts = ctx['standard_to_parts'][std_upper]
                # Prefer parts from BOQ
                bom_matches = matching_parts & ctx['bom_parts']
                if bom_matches:
                    for p in list(bom_matches)[:3]:
                        evidence.append(EvidenceItem(
                            source='product_fact', trust_tier='PRIMARY',
                            fact_key='standard', fact_value=f'{p} listed to {std_upper}',
                        ))
                else:
                    for p in list(matching_parts)[:2]:
                        evidence.append(EvidenceItem(
                            source='product_fact', trust_tier='PRIMARY',
                            fact_key='standard', fact_value=f'{p} listed to {std_upper}',
                        ))

        # 3b: Check for UL listing broadly (many atoms mention "UL listed" without specific number)
        if 'ul' in text_lower and 'listed' in text_lower and not standards_refs:
            ul_facts = self.pg.query(
                "SELECT DISTINCT part_number, fact_value FROM product_facts "
                "WHERE fact_key = 'standard' AND fact_value ILIKE 'UL%%' AND organisation_id = %s LIMIT 5",
                (ctx['org_id'],),
            )
            if ul_facts:
                evidence.append(EvidenceItem(
                    source='product_fact', trust_tier='PRIMARY',
                    fact_key='standard', fact_value=f'Simplex products UL listed ({len(ul_facts)} standards in KB)',
                ))

        # Step 4: BOQ part matching — check if atom's subject is in BOQ
        subject = atom.get('subject_entity', '')
        for part, desc in ctx['bom_descriptions'].items():
            desc_lower = desc.lower()
            if subject and (subject in desc_lower):
                evidence.append(EvidenceItem(
                    source='boq_item', trust_tier='PROJECT',
                    fact_key='selected_part', fact_value=f'{part}: {desc}',
                ))
                # Get facts for this BOQ part
                for f in ctx['bom_facts'].get(part, []):
                    evidence.append(EvidenceItem(
                        source='product_fact', trust_tier='PRIMARY',
                        fact_key=f['fact_key'], fact_value=f['fact_value'],
                        document_id=str(f['source_document_id']) if f.get('source_document_id') else None,
                    ))

        # Step 5: Panel/protocol context
        if ctx['locked_panel'] and ('panel' in text_lower or 'control' in text_lower or 'facu' in text_lower):
            evidence.append(EvidenceItem(
                source='project_context', trust_tier='PROJECT',
                fact_key='locked_panel_family', fact_value=ctx['locked_panel'],
            ))

        if ctx['locked_protocol'] and ('protocol' in text_lower or 'addressable' in text_lower or 'loop' in text_lower):
            evidence.append(EvidenceItem(
                source='project_context', trust_tier='PROJECT',
                fact_key='locked_protocol', fact_value=ctx['locked_protocol'],
            ))

        # Step 6: Neo4j graph for capability matching
        if self.neo4j and subject and not evidence:
            try:
                results = self.neo4j.query(
                    'MATCH (p:PartNumber)-[r]->(c) '
                    'WHERE toLower(p.device_class) CONTAINS $subject '
                    'RETURN p.part_number AS part, type(r) AS rel, c.key AS target, c.name AS name '
                    'LIMIT 5',
                    {'subject': subject},
                )
                for r in results:
                    evidence.append(EvidenceItem(
                        source='neo4j_graph', trust_tier='PRIMARY',
                        fact_key=r.get('rel', ''), fact_value=f'{r.get("part","")} → {r.get("name", r.get("target",""))}',
                    ))
            except Exception:
                pass

        # Step 7: Render context-aware verdict
        if not evidence:
            # Check if it's a submittal/service that's not in offer
            if axis_a in ('DOCUMENTATION_SUBMITTALS_TRAINING', 'WARRANTY_MAINTENANCE_SLA'):
                return VerdictResult(verdict='INSUFFICIENT_EVIDENCE',
                    statement='This service/submittal is not explicitly mentioned in our offer. To be confirmed.',
                    confidence=0.4, evidence=[], scope_decision=scope)
            return VerdictResult(verdict='INSUFFICIENT_EVIDENCE',
                                statement='Insufficient evidence from current selected BOM and datasheet library.',
                                confidence=0.3, evidence=[], scope_decision=scope)

        primary = [e for e in evidence if e.trust_tier == 'PRIMARY']
        if primary:
            top = primary[0]
            # Build context-aware statement (don't always mention panel)
            statement = _build_comply_statement(top, atom, ctx)
            if scope.note and 'partial' in scope.note.lower():
                return VerdictResult(
                    verdict='PARTIAL_CONDITIONAL',
                    statement=f'Comply for material/performance requirement. {scope.note}',
                    confidence=0.85, evidence=evidence, scope_decision=scope)
            return VerdictResult(
                verdict='COMPLY', statement=statement,
                confidence=0.9, evidence=evidence, scope_decision=scope)

        return VerdictResult(
            verdict='COMPLY',
            statement=f'Comply based on project BOM selection. {evidence[0].fact_value}.',
            confidence=0.75, evidence=evidence, scope_decision=scope)


    def _evaluate_service_atom(self, atom, ctx, scope):
        evidence = []
        text_lower = atom['text'].lower()
        for term in ctx['offer_terms']:
            if term['term_type'] == 'service_included':
                if any(kw in text_lower for kw in term['subject'].lower().split()):
                    evidence.append(EvidenceItem(
                        source='offer_term', trust_tier='PROJECT',
                        fact_key=term['term_type'], fact_value=term['value_text']))
        if evidence:
            return VerdictResult(verdict='COMPLY', statement=f'Comply. {evidence[0].fact_value}',
                                confidence=0.85, evidence=evidence, scope_decision=scope)
        return VerdictResult(verdict='INSUFFICIENT_EVIDENCE',
                            statement='Service/warranty requirement noted. To be confirmed in offer terms.',
                            confidence=0.4, evidence=[], scope_decision=scope)

    def get_paragraph_verdicts(self, run_id: str) -> list[dict]:
        """Aggregate atom verdicts to paragraph level — one row per paragraph.

        Priority: NOT_COMPLY > PARTIAL > INSUFFICIENT > COMPLY > BY_OTHERS > N/A
        Combined statement merges all atom statements.
        """
        raw = self.pg.query(
            'SELECT vr.*, sp.paragraph_ref, sp.text AS paragraph_text, sp.sort_key, '
            'ca.text AS atom_text, ca.axis_a '
            'FROM verdict_records vr '
            'JOIN spec_paragraphs sp ON sp.paragraph_id = vr.paragraph_id '
            'LEFT JOIN clause_atoms ca ON ca.atom_id = vr.atom_id '
            'WHERE vr.run_id = %s ORDER BY sp.sort_key, ca.ordinal',
            (run_id,),
        )

        # Group by paragraph_id
        para_groups = {}
        for r in raw:
            pid = str(r['paragraph_id'])
            if pid not in para_groups:
                para_groups[pid] = {
                    'paragraph_ref': r['paragraph_ref'],
                    'paragraph_text': r['paragraph_text'],
                    'sort_key': r['sort_key'],
                    'atom_verdicts': [],
                }
            para_groups[pid]['atom_verdicts'].append(dict(r))

        # Aggregate each paragraph
        PRIORITY = {'NOT_COMPLY': 0, 'PARTIAL_CONDITIONAL': 1, 'INSUFFICIENT_EVIDENCE': 2,
                     'COMPLY': 3, 'BY_OTHERS_OUT_OF_SCOPE': 4, 'NOT_APPLICABLE': 5}
        result = []
        for pid, group in sorted(para_groups.items(), key=lambda x: x[1]['sort_key']):
            verdicts = group['atom_verdicts']
            unique_verdicts = set(v['verdict'] for v in verdicts)

            # Determine overall verdict (worst case wins)
            overall = min(unique_verdicts, key=lambda v: PRIORITY.get(v, 99))

            # Build combined statement
            statements = []
            comply_parts = [v['statement'] for v in verdicts if v['verdict'] == 'COMPLY']
            by_others_parts = [v['statement'] for v in verdicts if v['verdict'] == 'BY_OTHERS_OUT_OF_SCOPE']
            insuff_parts = [v['statement'] for v in verdicts if v['verdict'] == 'INSUFFICIENT_EVIDENCE']

            if comply_parts and by_others_parts:
                # Mixed: comply for product, by others for installation
                overall = 'PARTIAL_CONDITIONAL'
                statement = 'Comply for material and product requirements. Installation, containment, and fixing by MEP Contractor — not in Simplex scope.'
            elif comply_parts and not by_others_parts:
                statement = comply_parts[0]
            elif by_others_parts and not comply_parts:
                statement = by_others_parts[0]
            elif insuff_parts:
                statement = insuff_parts[0]
            else:
                statement = verdicts[0]['statement'] if verdicts else ''

            # Collect all evidence
            all_evidence = []
            for v in verdicts:
                try:
                    ev = json.loads(v['evidence']) if isinstance(v['evidence'], str) else v['evidence']
                    if ev:
                        all_evidence.extend(ev)
                except (json.JSONDecodeError, TypeError):
                    pass

            confidence = max(v['confidence'] for v in verdicts) if verdicts else 0

            needs_review = overall in ('NOT_COMPLY', 'PARTIAL_CONDITIONAL', 'INSUFFICIENT_EVIDENCE')

            result.append({
                'paragraph_ref': group['paragraph_ref'],
                'paragraph_text': group['paragraph_text'],
                'overall_verdict': overall,
                'statement': statement,
                'confidence': confidence,
                'evidence': all_evidence[:5],  # Top 5 evidence items
                'atom_count': len(verdicts),
                'verdict_breakdown': {v: sum(1 for x in verdicts if x['verdict'] == v) for v in unique_verdicts},
                'needs_review': needs_review,
            })

        return result


def _build_comply_statement(top_evidence: EvidenceItem, atom: dict, ctx: dict) -> str:
    """Build a context-aware compliance statement matching the paragraph's subject."""
    axis_a = atom.get('axis_a', '')
    subject = atom.get('subject_entity', '')
    fk = top_evidence.fact_key
    fv = top_evidence.fact_value

    if fk == 'standard':
        return f'Comply. Simplex products {fv}.'
    if axis_a == 'DETECTION_DEVICES' or subject in ('detector', 'sensor'):
        parts = [d for p, d in ctx['bom_descriptions'].items() if 'detector' in d.lower() or 'sensor' in d.lower()]
        return f'Comply. Selected detectors as per BOQ: {parts[0][:80]}.' if parts else f'Comply. {fv}.'
    if axis_a == 'MANUAL_INITIATION' or subject in ('call point', 'mcp'):
        parts = [d for p, d in ctx['bom_descriptions'].items() if 'pull' in d.lower() or 'mcp' in d.lower()]
        return f'Comply. Selected MCP as per BOQ: {parts[0][:80]}.' if parts else f'Comply. {fv}.'
    if axis_a == 'PANELS_REPEATERS_ECC' or subject == 'panel':
        panel = ctx.get('locked_panel', '')
        return f'Comply. Selected panel: {panel}.' if panel else f'Comply. {fv}.'
    if axis_a == 'NOTIFICATION_EVACUATION_VOICE':
        return f'Comply based on selected Simplex notification appliances. {fv}.'
    if axis_a == 'CODES_STANDARDS_AUTHORITY':
        return f'Comply. {fv}.'
    if fk == 'selected_part':
        return f'Comply based on selected BOQ item: {fv}.'
    if fk == 'locked_panel_family':
        return f'Comply. Selected panel: {fv}.'
    if fk == 'locked_protocol':
        return f'Comply. Selected protocol: {fv}.'
    return f'Comply. {fk}: {fv}.'


def _evidence_to_dict(e: EvidenceItem) -> dict:
    return {k: getattr(e, k) for k in ('source', 'trust_tier', 'fact_key', 'fact_value',
                                         'document_id', 'page_id', 'page_no', 'block_id', 'text_excerpt')}


def _review_status(result: VerdictResult) -> str:
    if result.verdict in ('NOT_COMPLY', 'PARTIAL_CONDITIONAL', 'INSUFFICIENT_EVIDENCE'):
        return 'flagged'
    return 'pending'
