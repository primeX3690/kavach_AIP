"""Users, passwords (PBKDF2-HMAC-SHA256), TOTP MFA (RFC 6238), signed bearer tokens, brute-force lockout."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set

from kavach_shared.audit import AuditLog

from .abac import Subject


class AuthError(Exception):
    pass


def hash_password(password: str, salt: Optional[bytes] = None, iters: int = 200_000) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iters)
    return f"pbkdf2${iters}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(calc, bytes.fromhex(dk))
    except (ValueError, TypeError):
        return False


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def totp(secret_b32: str, t: Optional[float] = None, step: int = 30, digits: int = 6) -> str:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    counter = int((time.time() if t is None else t) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)).zfill(digits)


def verify_totp(secret_b32: str, code: str, t: Optional[float] = None, window: int = 1) -> bool:
    now = time.time() if t is None else t
    return any(hmac.compare_digest(totp(secret_b32, now + d * 30), str(code).strip()) for d in range(-window, window + 1))


@dataclass
class UserRecord:
    username: str
    pw_hash: str
    totp_secret: str
    roles: Set[str]
    clearance: str = "RESTRICTED"
    compartments: Set[str] = field(default_factory=set)
    units: Set[str] = field(default_factory=set)
    disabled: bool = False
    mode: str = "DEFENSE_MODE"


_DUMMY = hash_password("not-a-real-user")


class UserStore:
    def __init__(self, audit: Optional[AuditLog] = None, clock: Callable[[], float] = time.time,
                 max_failures: int = 5, lockout_s: float = 300.0):
        self.users: Dict[str, UserRecord] = {}
        self.audit, self.clock, self.max_failures, self.lockout_s = audit, clock, max_failures, lockout_s
        self._fail: Dict[str, Any] = {}

    def add(self, username: str, password: str, roles: Set[str], clearance: str = "RESTRICTED", compartments: Optional[Set[str]] = None,
            units: Optional[Set[str]] = None, mode: str = "DEFENSE_MODE") -> str:
        secret = new_totp_secret()
        self.users[username] = UserRecord(username, hash_password(password), secret, set(roles), clearance, set(compartments or ()), set(units or ()), mode=mode)
        return secret

    def subject(self, username: str) -> Subject:
        u = self.users[username]
        return Subject(u.username, set(u.roles), u.clearance, set(u.compartments), set(u.units), mfa_verified=True, mode=u.mode)

    def authenticate(self, username: str, password: str, code: str) -> Subject:
        now = self.clock()
        rec = self._fail.get(username, {"n": 0, "until": 0.0})
        if rec["until"] > now:
            self._log(username, "LOGIN", "DENY", {"reason": "locked"})
            raise AuthError("invalid credentials")
        u = self.users.get(username)
        pw_ok = verify_password(password, u.pw_hash if u else _DUMMY)          # always burn the same CPU: no user enumeration
        mfa_ok = bool(u) and verify_totp(u.totp_secret, code, now)
        if not (u and not u.disabled and pw_ok and mfa_ok):
            rec["n"] += 1
            if rec["n"] >= self.max_failures:
                rec["until"], rec["n"] = now + self.lockout_s, 0
            self._fail[username] = rec
            self._log(username, "LOGIN", "DENY", {"reason": "bad credentials"})
            raise AuthError("invalid credentials")
        self._fail.pop(username, None)
        self._log(username, "LOGIN", "ALLOW", {})
        return self.subject(username)

    def _log(self, actor, action, outcome, details):
        if self.audit:
            self.audit.record(actor, action, "auth", outcome, details)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class TokenService:
    def __init__(self, key: Optional[bytes] = None, ttl_s: float = 3600.0, clock: Callable[[], float] = time.time):
        self.key, self.ttl, self.clock = key or secrets.token_bytes(32), ttl_s, clock
        self.revoked: Set[str] = set()

    def issue(self, username: str) -> str:
        payload = _b64(json.dumps({"sub": username, "exp": self.clock() + self.ttl, "jti": secrets.token_hex(8)}).encode())
        return f"v1.{payload}.{_b64(hmac.new(self.key, payload.encode(), hashlib.sha256).digest())}"

    def verify(self, token: str) -> Dict[str, Any]:
        try:
            ver, payload, sig = token.split(".")
            if ver != "v1" or not hmac.compare_digest(_unb64(sig), hmac.new(self.key, payload.encode(), hashlib.sha256).digest()):
                raise AuthError("bad token")
            data = json.loads(_unb64(payload))
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise AuthError("bad token") from exc
        if data["exp"] < self.clock() or data["jti"] in self.revoked:
            raise AuthError("expired or revoked")
        return data

    def revoke(self, token: str) -> None:
        try:
            self.revoked.add(self.verify(token)["jti"])
        except AuthError:
            pass
