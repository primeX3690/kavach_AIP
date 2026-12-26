"""Human-in-the-loop action workflow (decision support).

Allowed kinds are intentionally limited to information / ISR actions. Weapon tasking, fire control and
engagement authorisation are OUT OF SCOPE for this platform: approved requests are published on
action.approved for consumption by external systems under their own legal command authority."""
from __future__ import annotations

import time
import uuid
from typing import Any, Callable, Dict, Optional

from kavach_shared.audit import AuditLog
from kavach_shared.bus import Bus
from kavach_shared.corridors import CivilCorridorMonitor
from kavach_shared.schemas import Topics, Track
from kavach_shared.zones import ZoneRegistry

from ..auth.abac import PolicyEngine, Resource, Subject

ALLOWED_KINDS = {
    "SENSOR_RETASK": 1,
    "ALERT_DISSEMINATE": 1,
    "REPORT_ESCALATE": 2,
    "SWARM_RECON_TASK": 1,
    "ORBITAL_PASS_LOCK": 1,
    "MULTI_AGENCY_ALERT": 2,
}   # kind -> required approvals

# Closed-loop automated tactical playbooks (human-in-the-loop approval required before execution)
TACTICAL_PLAYBOOKS: Dict[str, Dict[str, Any]] = {
    "DARK_VESSEL_RF_RESPONSE": {
        "name": "Dark Vessel + RF Anomaly Response",
        "trigger_events": ["AIS_DARK", "OSINT_AIS_DARK_GAP", "POSSIBLE_SPOOFING", "OSINT_GPS_SPOOF_JUMP"],
        "steps": [
            {"kind": "SWARM_RECON_TASK", "desc": "Task nearest SwarmOS recon drone for EO/IR visual confirmation"},
            {"kind": "ORBITAL_PASS_LOCK", "desc": "Lock upcoming LEO SAR/Optical pass over last known position"},
            {"kind": "MULTI_AGENCY_ALERT", "desc": "Dispatch Navy + Coast Guard + Intel alert package"},
        ],
    },
    "SWARM_JAMMING_RESPONSE": {
        "name": "Drone Link-Jamming & VIO Switch Response",
        "trigger_events": ["DRONE_LINK_JAMMED", "SWARM_THREAT_DETECTION"],
        "steps": [
            {"kind": "SENSOR_RETASK", "desc": "Cue passive RF-DF array to geolocate jammer emitter"},
            {"kind": "ALERT_DISSEMINATE", "desc": "Broadcast EW jamming warning to joint air/land desks"},
        ],
    },
    "GRID_CYBER_PHYSICAL_RESPONSE": {
        "name": "Critical Substation Anomaly Response",
        "trigger_events": ["GRID_SUB_ALERT", "GRID_OUTAGE"],
        "steps": [
            {"kind": "SWARM_RECON_TASK", "desc": "Deploy local UAV inspection flight over affected substation"},
            {"kind": "REPORT_ESCALATE", "desc": "Escalate correlated physical/cyber report to joint command"},
        ],
    },
}


class ActionError(Exception):
    pass


class ActionCenter:
    def __init__(self, bus: Bus, policy: PolicyEngine, audit: Optional[AuditLog] = None,
                 ttl_s: float = 300.0, clock: Callable[[], float] = time.time,
                 corridors: Optional[ZoneRegistry] = None):
        self.bus, self.policy, self.audit, self.ttl_s, self.clock = bus, policy, audit, ttl_s, clock
        self.requests: Dict[str, Dict[str, Any]] = {}
        self.corridor_monitor = CivilCorridorMonitor(corridors or ZoneRegistry())

    def trigger_playbook(self, requester: Subject, playbook_id: str, target: str,
                         justification: str, resource: Resource) -> list[str]:
        """Instantiate all human-in-the-loop action requests for a closed-loop playbook."""
        pb = TACTICAL_PLAYBOOKS.get(playbook_id)
        if pb is None:
            raise ActionError(f"unknown playbook: {playbook_id}")
        created = []
        for step in pb["steps"]:
            rid = self.create(requester, step["kind"], target, f"[{playbook_id}] {step['desc']} — {justification}", resource)
            created.append(rid)
        return created

    def start(self) -> None:
        self.bus.subscribe(Topics.TRACK_UPDATED, self._on_track)

    def _on_track(self, _subject: str, message: Dict[str, Any]) -> None:
        track = Track.from_dict(message)
        for event in self.corridor_monitor.observe(track):
            if self.audit:
                self.audit.record("action-center", "AIRSPACE_CORRIDOR_NOTIFICATION",
                                  event.details["corridor_id"], "OK", {"track_id": track.track_id})
            self.bus.publish(Topics.EVENT, event.to_dict())

    def create(self, requester: Subject, kind: str, target: str, justification: str, resource: Resource) -> str:
        if kind not in ALLOWED_KINDS:
            raise ActionError(f"action kind not permitted by platform policy: {kind}")
        if not justification.strip():
            raise ActionError("justification required")
        if not self.policy.decide(requester, "action:request", resource).allow:
            raise ActionError("not authorised to request")
        rid = "A-" + uuid.uuid4().hex[:8]
        self.requests[rid] = {"id": rid, "kind": kind, "target": target, "justification": justification,
                              "requester": requester.user_id, "approvals": [], "status": "PENDING",
                              "created": self.clock(), "resource": resource.id}
        self._log(requester.user_id, "ACTION_REQUEST", rid, {"kind": kind})
        self.bus.publish(Topics.ACTION_REQUESTED, {"id": rid, "kind": kind, "target": target})
        return rid

    def approve(self, approver: Subject, rid: str, resource: Resource) -> str:
        r = self.requests.get(rid)
        if r is None:
            raise ActionError("unknown request")
        if r["status"] != "PENDING":
            raise ActionError(f"request is {r['status']}")
        if self.clock() - r["created"] > self.ttl_s:
            r["status"] = "EXPIRED"
            self._log(approver.user_id, "ACTION_EXPIRED", rid, {})
            raise ActionError("request expired")
        if approver.user_id == r["requester"]:
            raise ActionError("requester cannot approve own request")
        if approver.user_id in r["approvals"]:
            raise ActionError("already approved by this user")
        if not self.policy.decide(approver, "action:approve", resource).allow:
            raise ActionError("not authorised to approve")
        r["approvals"].append(approver.user_id)
        self._log(approver.user_id, "ACTION_APPROVE", rid, {"n": len(r["approvals"])})
        if len(r["approvals"]) >= ALLOWED_KINDS[r["kind"]]:
            r["status"] = "APPROVED"
            self.bus.publish(Topics.ACTION_APPROVED, {"id": rid, "kind": r["kind"], "target": r["target"],
                                                      "approvers": list(r["approvals"])})
        return r["status"]

    def reject(self, approver: Subject, rid: str, resource: Resource, reason: str) -> None:
        r = self.requests[rid]
        if not self.policy.decide(approver, "action:approve", resource).allow:
            raise ActionError("not authorised")
        r["status"] = "REJECTED"
        self._log(approver.user_id, "ACTION_REJECT", rid, {"reason": reason})

    def _log(self, actor, action, rid, details):
        if self.audit:
            self.audit.record(actor, action, rid, "OK", details)
