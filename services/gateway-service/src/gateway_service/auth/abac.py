"""Attribute-based access control layered on RBAC. Deny by default; every decision is audited.
Rules: role grants permission AND clearance >= classification AND compartments(resource) subset of
compartments(subject) AND (resource unit is None OR in subject units) [need-to-know]."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Set

from kavach_shared.audit import AuditLog
from kavach_shared.schemas import CLASSIFICATIONS

from .rbac import role_allows


# Multi-tenant operational modes
CIVILIAN_ALLOWED_DOMAINS = {"LAND", "HUMINT", "GRID", "SOCMINT", "CIVIL"}
CIVILIAN_EVENT_PREFIXES = ("SOCMINT", "GRID", "CRIME", "PUBLIC_SAFETY", "GEOFENCE_BREACH", "LOITERING")


def tenant_mode_allows_item(mode: str, item: dict) -> bool:
    """Enforce strict DEFENSE_MODE vs CIVILIAN_SAFETY_MODE isolation."""
    if mode != "CIVILIAN_SAFETY_MODE":
        return True
    # Events
    if "severity" in item and "summary" in item:
        etype = str(item.get("type", "")).upper()
        return etype.startswith(CIVILIAN_EVENT_PREFIXES)
    # Entities / tracks / graph nodes
    domain = str(item.get("domain", "")).upper()
    kind = str(item.get("kind", "")).upper()
    if kind in ("MISSILETRACK", "ORBITALASSET", "LAUNCHSITE", "DRONESWARM", "UAV_DRONE", "AIRCRAFT", "VESSEL"):
        return False
    if "DRONE" in kind or "UAV" in kind or "MISSILE" in kind or "SATELLITE" in kind:
        return False
    if domain and domain not in CIVILIAN_ALLOWED_DOMAINS:
        return False
    return True


@dataclass
class Subject:
    user_id: str
    roles: Set[str]
    clearance: str = "RESTRICTED"
    compartments: Set[str] = field(default_factory=set)
    units: Set[str] = field(default_factory=set)
    mfa_verified: bool = False
    mode: str = "DEFENSE_MODE"


@dataclass
class Resource:
    id: str
    classification: str = "RESTRICTED"
    compartments: Set[str] = field(default_factory=set)
    unit: Optional[str] = None


@dataclass
class Decision:
    allow: bool
    reasons: List[str]


class PolicyEngine:
    def __init__(self, audit: Optional[AuditLog] = None, require_mfa_for: Set[str] = frozenset({"action:approve"})):
        self.audit, self.require_mfa_for = audit, set(require_mfa_for)

    def decide(self, s: Subject, permission: str, r: Resource) -> Decision:
        why: List[str] = []
        if not role_allows(s.roles, permission):
            why.append("role lacks permission")
        if CLASSIFICATIONS.get(s.clearance, -1) < CLASSIFICATIONS.get(r.classification, 99):
            why.append("insufficient clearance")
        if not r.compartments <= s.compartments:
            why.append("missing compartment")
        if r.unit is not None and r.unit not in s.units and "JOINT" not in s.units:
            why.append("outside need-to-know unit")
        if permission in self.require_mfa_for and not s.mfa_verified:
            why.append("MFA required")
        d = Decision(not why, why or ["ok"])
        if self.audit:
            self.audit.record(s.user_id, permission, r.id, "ALLOW" if d.allow else "DENY", {"reasons": d.reasons})
        return d
