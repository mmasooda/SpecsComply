from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ScopeMode(str, Enum):
    SUPPLY_SUPERVISION = 'SUPPLY_SUPERVISION'
    FULL_INSTALL = 'FULL_INSTALL'
    SECOND_THIRD_FIX = 'SECOND_THIRD_FIX'


@dataclass(frozen=True)
class ScopeDecision:
    verdict: str
    note: str | None = None


def route_installation_atom(scope_mode: str | None, atom_text: str) -> ScopeDecision | None:
    text = (atom_text or '').lower()
    if not any(k in text for k in ['install', 'mount', 'fix', 'cable', 'conduit', 'containment', 'wiring', 'builder', 'first in place', 'first-in-place']):
        return None
    if scope_mode == ScopeMode.SUPPLY_SUPERVISION.value:
        return ScopeDecision('BY_OTHERS', 'Installation done by others. Not in our scope except supervision, programming, testing and commissioning.')
    if scope_mode == ScopeMode.SECOND_THIRD_FIX.value:
        if any(k in text for k in ['conduit', 'trunking', 'containment', 'first fix', 'first-fix', 'builder', 'embedded']):
            return ScopeDecision('BY_OTHERS', 'First-fix and containment works are by others. Our scope is limited to second-fix, third-fix, programming, testing and commissioning.')
    return None
