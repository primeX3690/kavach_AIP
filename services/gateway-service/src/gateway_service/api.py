"""Gateway HTTP API (framework-free, fully testable without sockets via GatewayApp.handle)."""
from __future__ import annotations

import json
import threading
import mimetypes
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from kavach_shared.audit import AuditLog
from kavach_shared.bus import Bus
from kavach_shared.schemas import Topics
from kavach_shared.zones import ZoneRegistry

from .auth.abac import PolicyEngine, Resource, Subject, tenant_mode_allows_item
from .auth.identity import AuthError, TokenService, UserStore
from .auth.rbac import role_allows
from .cop import CommonOperatingPicture
from .hub import Client, Hub
from .routes.action_center import ActionCenter, ActionError, TACTICAL_PLAYBOOKS

MAX_BODY = 1_000_000
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                    "Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "same-origin"}
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)
    stream: Optional[Client] = None


def jresp(status: int, obj: Any) -> Response:
    return Response(status, json.dumps(obj, default=str).encode(), {"Content-Type": "application/json"})


class RateLimiter:
    def __init__(self, burst: int = 60, per_s: float = 20.0, clock: Callable[[], float] = time.time):
        self.burst, self.per_s, self.clock, self.b = burst, per_s, clock, {}

    def allow(self, key: str) -> bool:
        now = self.clock()
        tokens, last = self.b.get(key, (self.burst, now))
        tokens = min(self.burst, tokens + (now - last) * self.per_s)
        if tokens < 1:
            self.b[key] = (tokens, now)
            return False
        self.b[key] = (tokens - 1, now)
        return True


class GatewayApp:
    def __init__(self, bus: Bus, cop: CommonOperatingPicture, users: UserStore, tokens: TokenService, policy: PolicyEngine,
                 audit: AuditLog, actions: ActionCenter, executor, zones: ZoneRegistry, receiver=None,
                 frontend_dir: Optional[str] = None, clock: Callable[[], float] = time.time, rate: Optional[RateLimiter] = None,
                 graph=None, rag=None, geoint=None, socmint=None):
        self.bus, self.cop, self.users, self.tokens, self.policy, self.audit = bus, cop, users, tokens, policy, audit
        self.actions, self.executor, self.zones, self.receiver = actions, executor, zones, receiver
        self.graph, self.rag, self.geoint, self.socmint = graph, rag, geoint, socmint
        self.frontend_dir, self.clock = frontend_dir, clock
        self.rate = rate or RateLimiter(clock=clock)
        self.read_policy = PolicyEngine(None, set())          # un-audited fast path for bulk reads; one audit line per API call instead
        self.hub = Hub()
        self.lock = threading.RLock()        # serialises all state mutation in single-process deployments (demo/dev/test)
        self._action_res: Dict[str, Resource] = {}
        bus.subscribe(Topics.TRACK_UPDATED, self._push_track)
        bus.subscribe(Topics.EVENT, self._push_event)
        bus.subscribe(Topics.ACTION_REQUESTED, lambda s, m: self._push_action(m))
        bus.subscribe(Topics.ACTION_APPROVED, lambda s, m: self._push_action(dict(m, status="APPROVED")))

    # ---------------- access helpers ----------------
    def _visible(self, s: Subject, item: Dict[str, Any]) -> bool:
        if not tenant_mode_allows_item(getattr(s, "mode", "DEFENSE_MODE"), item):
            return False
        if "severity" in item and "summary" in item:                       # an event
            res = self.cop.event_resource(item)
            perm, rid = "event:read", item.get("event_id", "?")
        else:
            res = {"classification": item.get("classification", "RESTRICTED"), "unit": item.get("unit")}
            perm, rid = "track:read", item.get("entity_id", "?")
        return self.read_policy.decide(s, perm, Resource(rid, res["classification"], set(), res["unit"])).allow

    def _push_track(self, subject: str, m: Dict[str, Any]) -> None:
        v = self.cop.view(m)
        self.hub.push("track", v, lambda s: self._visible(s, v))

    def _push_event(self, subject: str, m: Dict[str, Any]) -> None:
        self.hub.push("event", m, lambda s: self._visible(s, m))

    def _push_action(self, m: Dict[str, Any]) -> None:
        brief = {"id": m.get("id"), "kind": m.get("kind"), "status": m.get("status", "PENDING")}
        self.hub.push("action", brief, lambda s: role_allows(s.roles, "action:request") or role_allows(s.roles, "action:approve"))

    # ---------------- entry point ----------------
    def handle(self, method: str, path: str, headers: Dict[str, str], body: bytes = b"", client: str = "-") -> Response:
        h = {k.lower(): v for k, v in headers.items()}
        try:
            with self.lock:
                resp = self._route(method.upper(), path, h, body, client)
        except AuthError as exc:
            resp = jresp(401, {"error": str(exc)})
        except ActionError as exc:
            resp = jresp(400, {"error": str(exc)})
        except ValueError as exc:
            resp = jresp(400, {"error": f"bad request: {exc}"})
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        if resp.headers.get("Content-Type", "").startswith("text/html"):
            resp.headers["Content-Security-Policy"] = CSP
        return resp

    def _json(self, body: bytes) -> Dict[str, Any]:
        if len(body) > MAX_BODY:
            raise ValueError("body too large")
        try:
            d = json.loads(body or b"{}")
        except json.JSONDecodeError as exc:
            raise ValueError("invalid JSON") from exc
        if not isinstance(d, dict):
            raise ValueError("JSON object expected")
        return d

    def _auth(self, h: Dict[str, str], qs: Dict[str, List[str]]) -> Tuple[Subject, str]:
        tok = ""
        a = h.get("authorization", "")
        if a.lower().startswith("bearer "):
            tok = a[7:].strip()
        elif qs.get("token"):
            tok = qs["token"][0]
        data = self.tokens.verify(tok)
        return self.users.subject(data["sub"]), tok

    def _route(self, method: str, path: str, h: Dict[str, str], body: bytes, client: str) -> Response:
        u = urllib.parse.urlsplit(path)
        p, qs = u.path, urllib.parse.parse_qs(u.query)
        if len(body) > MAX_BODY:
            return jresp(413, {"error": "body too large"})
        if p == "/healthz":
            return jresp(200, {"ok": True})
        if method == "GET" and (p == "/" or p.startswith("/static/")):
            return self._static("index.html" if p == "/" else p[len("/static/"):])
        if not self.rate.allow(f"{client}:{p if p.startswith('/edge') else 'api'}"):
            return jresp(429, {"error": "rate limited"})
        if method == "POST" and p == "/edge/ingest":
            return self._edge_ingest(body)
        if method == "POST" and p == "/api/login":
            d = self._json(body)
            try:
                s = self.users.authenticate(str(d.get("username", "")), str(d.get("password", "")), str(d.get("totp", "")))
            except AuthError:
                return jresp(401, {"error": "invalid credentials"})
            return jresp(200, {"token": self.tokens.issue(s.user_id), "user": self._me(s)})
        subject, token = self._auth(h, qs)
        now = self.clock()
        if method == "POST" and p == "/api/logout":
            self.tokens.revoke(token)
            return jresp(200, {"ok": True})
        if method == "GET" and p == "/api/me":
            return jresp(200, self._me(subject))
        if method == "GET" and p == "/api/state":
            ents = [e for e in self.cop.entities() if self._visible(subject, e)]
            evs = [e for e in self.cop.events(now - 86400, None, None, 100) if self._visible(subject, e)]
            self.audit.record(subject.user_id, "READ_STATE", "cop", "ALLOW", {"entities": len(ents), "events": len(evs)})
            return jresp(200, {"now": now, "me": self._me(subject), "entities": ents, "events": evs[:100],
                               "zones": [z.to_dict() for z in self.zones.zones.values()]})
        if method == "GET" and p == "/api/stream":
            c = self.hub.add(subject)
            self.audit.record(subject.user_id, "OPEN_STREAM", "cop", "ALLOW", {})
            return Response(200, b"", {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}, stream=c)
        if method == "GET" and p == "/api/zones":
            return jresp(200, [z.to_dict() for z in self.zones.zones.values()])
        if method == "GET" and p == "/api/cot":
            ents = [e for e in self.cop.entities() if self._visible(subject, e)]
            xml_body = self.cop.export_cot_xml(ents)
            self.audit.record(subject.user_id, "EXPORT_COT", "cop", "ALLOW", {"entities": len(ents)})
            return Response(200, xml_body.encode("utf-8"), {"Content-Type": "application/xml; charset=utf-8"})
        if method == "GET" and p.startswith("/api/graph/"):
            eid = urllib.parse.unquote(p[len("/api/graph/"):])
            hops = max(1, min(4, int(qs.get("hops", ["2"])[0])))
            if self.graph is None or not hasattr(self.graph, "k_hop_subgraph"):
                return jresp(200, {"center": eid, "hops": hops, "nodes": [], "edges": []})
            sg = self.graph.k_hop_subgraph(eid, max_hops=hops)
            if subject.mode == "CIVILIAN_SAFETY_MODE":
                allowed_nodes = [n for n in sg.get("nodes", []) if tenant_mode_allows_item(subject.mode, n)]
                allowed_ids = {n["id"] for n in allowed_nodes}
                sg = {
                    "center": eid,
                    "hops": hops,
                    "nodes": allowed_nodes,
                    "edges": [e for e in sg.get("edges", []) if e["src"] in allowed_ids and e["dst"] in allowed_ids],
                }
            return jresp(200, sg)
        if method == "GET" and p == "/api/layers/int":
            is_civ = subject.mode == "CIVILIAN_SAFETY_MODE"
            return jresp(200, {
                "swaths": [] if is_civ else (list(self.geoint.swaths.values()) if self.geoint else []),
                "geoint_alerts": [] if is_civ else (list(self.geoint.change_alerts[-50:]) if self.geoint else []),
                "socmint_reports": list(self.socmint.reports[-50:]) if self.socmint else [],
            })
        if method == "GET" and p == "/api/sitrep":
            if self.rag is None:
                return jresp(503, {"error": "RAG engine not configured"})
            since_s = min(float(qs.get("since_s", ["3600"])[0]), 30 * 86400)
            focus = qs.get("focus", [None])[0]
            res = self.rag.generate_sitrep(lambda item: self._visible(subject, item), since_s=since_s, focus_entity_id=focus)
            self.audit.record(subject.user_id, "SITREP", "aip", "ALLOW", {"source": res.get("source")})
            return jresp(200, res)
        if method == "GET" and p == "/api/playbooks":
            return jresp(200, TACTICAL_PLAYBOOKS)
        if method == "POST" and p == "/api/playbooks/trigger":
            d = self._json(body)
            ent = self.cop.entity(str(d.get("entity_id", "")))
            if not ent or not self._visible(subject, ent):
                return jresp(404, {"error": "entity not found"})
            res = Resource(ent["entity_id"], ent["classification"], set(), ent["unit"])
            rids = self.actions.trigger_playbook(
                subject, str(d.get("playbook_id", "")), ent["entity_id"],
                str(d.get("justification", "Automated threat playbook"))[:200], res,
            )
            for rid in rids:
                self._action_res[rid] = res
            return jresp(201, {"playbook_id": d.get("playbook_id"), "created_action_ids": rids})
        if method == "GET" and p == "/api/replay":
            since_s = min(float(qs.get("since_s", ["3600"])[0]), 30 * 86400)
            ents = [e for e in self.cop.entities() if self._visible(subject, e)]
            snapshots = []
            for e in ents:
                pts = self.cop.history(e["key"], now - since_s)
                if pts:
                    snapshots.append({"entity_id": e["entity_id"], "kind": e["kind"], "domain": e["domain"],
                                      "affiliation": e.get("affiliation", "UNKNOWN"), "points": pts[-120:]})
            return jresp(200, {"now": now, "since_s": since_s, "tracks": snapshots})
        if method == "GET" and p.startswith("/api/history/"):
            ent = self.cop.entity(urllib.parse.unquote(p[len("/api/history/"):]))
            if not ent or not self._visible(subject, ent):
                return jresp(404, {"error": "not found"})
            since = float(qs.get("since_s", ["86400"])[0])
            return jresp(200, self.cop.history(ent["key"], now - min(since, 30 * 86400)))
        if method == "POST" and p == "/api/query":
            q = str(self._json(body).get("q", ""))[:500]
            if not role_allows(subject.roles, "track:read"):
                return jresp(403, {"error": "forbidden"})
            res = self.executor.execute(q, lambda item: self._visible(subject, item), mode=subject.mode)
            self.audit.record(subject.user_id, "QUERY", "aip", "ALLOW" if res.get("ok") else "DENY",
                              {"q": q, "intent": res.get("intent"), "n": len(res.get("results", [])), "planner": res.get("planner")})
            return jresp(200, res)
        if method == "GET" and p == "/api/actions":
            out = [dict(a) for a in self.actions.requests.values()
                   if a["requester"] == subject.user_id or role_allows(subject.roles, "action:approve")]
            return jresp(200, sorted(out, key=lambda a: -a["created"]))
        if method == "POST" and p == "/api/actions":
            d = self._json(body)
            ent = self.cop.entity(str(d.get("entity_id", "")))
            if not ent or not self._visible(subject, ent):
                return jresp(404, {"error": "entity not found"})
            res = Resource(ent["entity_id"], ent["classification"], set(), ent["unit"])
            rid = self.actions.create(subject, str(d.get("kind", "")), str(d.get("target", ent["entity_id"]))[:80], str(d.get("justification", "")), res)
            self._action_res[rid] = res
            return jresp(201, {"id": rid, "status": "PENDING"})
        m = re.fullmatch(r"/api/actions/(A-[0-9a-f]{8})/(approve|reject)", p)
        if method == "POST" and m:
            rid, verb = m.groups()
            res = self._action_res.get(rid)
            if res is None or rid not in self.actions.requests:
                return jresp(404, {"error": "unknown request"})
            try:
                if verb == "approve":
                    return jresp(200, {"id": rid, "status": self.actions.approve(subject, rid, res)})
                self.actions.reject(subject, rid, res, str(self._json(body).get("reason", ""))[:200])
                return jresp(200, {"id": rid, "status": "REJECTED"})
            except ActionError as exc:
                return jresp(403, {"error": str(exc)})
        if p.startswith("/api/audit") and method == "GET":
            if not role_allows(subject.roles, "audit:read"):
                return jresp(403, {"error": "forbidden"})
            if p == "/api/audit/verify":
                ok, bad = AuditLog.verify(self.audit.entries)
                return jresp(200, {"ok": ok, "first_bad_index": bad, "entries": len(self.audit.entries)})
            n = min(int(qs.get("limit", ["100"])[0]), 1000)
            return jresp(200, self.audit.entries[-n:])
        return jresp(404, {"error": "not found"})

    def _me(self, s: Subject) -> Dict[str, Any]:
        return {"user": s.user_id, "roles": sorted(s.roles), "clearance": s.clearance, "units": sorted(s.units),
                "compartments": sorted(s.compartments), "mode": getattr(s, "mode", "DEFENSE_MODE")}

    def _edge_ingest(self, body: bytes) -> Response:
        if self.receiver is None:
            return jresp(503, {"status": "NOT_CONFIGURED"})
        env = self._json(body)
        status = self.receiver.receive(env)
        code = {"ACCEPTED": 200, "DUPLICATE": 200, "REJECTED_SIGNATURE": 403, "REJECTED_TAMPER": 409, "ERROR_RETRY": 503}.get(status, 500)
        return jresp(code, {"status": status})

    def _static(self, name: str) -> Response:
        if not self.frontend_dir or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            return jresp(404, {"error": "not found"})
        path = os.path.join(self.frontend_dir, name)
        if not os.path.isfile(path):
            return jresp(404, {"error": "not found"})
        with open(path, "rb") as fh:
            data = fh.read()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if name.endswith(".js"):
            ctype = "application/javascript"
        return Response(200, data, {"Content-Type": ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/javascript")) else "")})
