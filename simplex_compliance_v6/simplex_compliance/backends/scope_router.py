"""Deterministic scope-of-work router.

From chatgptspecs.txt Section D:
  Scope 1: Supply + supervision + programming + T&C
           → All physical installation paragraphs: "By others. Not in our scope."
  Scope 2: Supply + full installation + programming + T&C
           → Installation paragraphs fully applicable.
  Scope 3: Supply + 2nd fix + 3rd fix only (no 1st fix / no conduit)
           → 1st fix / conduit / containment paragraphs: out of scope
           → Cabling, device fixing, programming, T&C: in scope

This router runs BEFORE any LLM/semantic reasoning. It is deterministic.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Installation-related domain headings
INSTALLATION_DOMAINS = {
    'INSTALLATION_MOUNTING_SPACING',
    'CABLING_CONTAINMENT_CONDUIT',
}

# First-fix specific keywords (conduit, containment, embedded)
FIRST_FIX_KEYWORDS = [
    'conduit', 'containment', 'emt', 'trunking', 'raceway', 'embedded',
    'first fix', '1st fix', 'chasing', 'core drilling', 'sleeve',
    'firestopping', 'fire barrier', 'penetration', 'back box',
    'outlet box', 'junction box',
]

# Second-fix keywords (cabling)
SECOND_FIX_KEYWORDS = [
    'cable', 'cabling', 'wiring', 'wire', 'conductor', 'pull wire',
    'terminate', 'termination', 'glanding', 'labeling', 'cable label',
    'second fix', '2nd fix',
]

# Third-fix keywords (device mounting)
THIRD_FIX_KEYWORDS = [
    'mount', 'mounting', 'fix', 'fixing', 'install device', 'device installation',
    'bracket', 'clip', 'detector installation', 'sensor installation',
    'third fix', '3rd fix', 'final fix',
]


@dataclass
class ScopeDecision:
    """Result of scope routing for one clause atom."""
    in_scope: bool
    verdict: str           # IN_SCOPE, BY_OTHERS_OUT_OF_SCOPE
    responsible_party: str  # who is responsible
    note: str              # consultant-style explanation


def route_atom(atom: dict, scope_of_work: str) -> ScopeDecision:
    """Route a clause atom through the scope-of-work rules.

    Args:
        atom: dict with axis_a, axis_b, axis_c, text fields
        scope_of_work: SCOPE_1, SCOPE_2, or SCOPE_3

    Returns:
        ScopeDecision with verdict and explanation
    """
    axis_a = atom.get('axis_a', 'UNCLASSIFIED')
    axis_b = atom.get('axis_b', 'comply')
    axis_c = atom.get('axis_c', 'SIMPLEX_SUPPLY')
    text_lower = atom.get('text', '').lower()

    # Already classified as MEP contractor responsibility
    if axis_c == 'MEP_CONTRACTOR':
        return ScopeDecision(
            in_scope=False,
            verdict='BY_OTHERS_OUT_OF_SCOPE',
            responsible_party='MEP Contractor',
            note='Installation by MEP Contractor. Not in Simplex scope.',
        )

    # Scope 2: Full installation — everything is in scope
    if scope_of_work == 'SCOPE_2':
        return ScopeDecision(
            in_scope=True,
            verdict='IN_SCOPE',
            responsible_party='Simplex',
            note='Full installation scope — all items applicable.',
        )

    # Check if this atom is installation-related
    is_installation = (
        axis_a in INSTALLATION_DOMAINS
        or axis_b == 'install'
        or _has_keywords(text_lower, FIRST_FIX_KEYWORDS + SECOND_FIX_KEYWORDS + THIRD_FIX_KEYWORDS)
    )

    if not is_installation:
        # Non-installation atoms are always in scope
        return ScopeDecision(
            in_scope=True,
            verdict='IN_SCOPE',
            responsible_party='Simplex',
            note='Product/service requirement — in scope.',
        )

    # Scope 1: Supply + supervision only — ALL installation by others
    if scope_of_work == 'SCOPE_1':
        return ScopeDecision(
            in_scope=False,
            verdict='BY_OTHERS_OUT_OF_SCOPE',
            responsible_party='MEP Contractor',
            note='Installation by others. Not in our scope. Simplex scope is supply, supervision, programming, testing and commissioning only.',
        )

    # Scope 3: 2nd + 3rd fix only — 1st fix by others
    if scope_of_work == 'SCOPE_3':
        is_first_fix = _has_keywords(text_lower, FIRST_FIX_KEYWORDS)
        is_second_fix = _has_keywords(text_lower, SECOND_FIX_KEYWORDS)
        is_third_fix = _has_keywords(text_lower, THIRD_FIX_KEYWORDS)

        if is_first_fix and not (is_second_fix or is_third_fix):
            return ScopeDecision(
                in_scope=False,
                verdict='BY_OTHERS_OUT_OF_SCOPE',
                responsible_party='MEP Contractor',
                note='First fix (conduit, containment, embedded works) by MEP Contractor. Not in Simplex scope. Simplex scope is 2nd fix (cabling) and 3rd fix (device fixing) only.',
            )

        if is_first_fix and (is_second_fix or is_third_fix):
            # Mixed paragraph — partial scope
            return ScopeDecision(
                in_scope=True,
                verdict='IN_SCOPE',
                responsible_party='Simplex (partial)',
                note='Comply for cabling and device fixing. Conduit, containment, and embedded works by MEP Contractor.',
            )

        # Pure 2nd/3rd fix — in scope
        return ScopeDecision(
            in_scope=True,
            verdict='IN_SCOPE',
            responsible_party='Simplex',
            note='In scope — 2nd fix (cabling) and 3rd fix (device fixing) included.',
        )

    # Default: in scope
    return ScopeDecision(
        in_scope=True,
        verdict='IN_SCOPE',
        responsible_party='Simplex',
        note='In scope.',
    )


def _has_keywords(text: str, keywords: list[str]) -> bool:
    """Check if text contains any of the keywords."""
    return any(kw in text for kw in keywords)
