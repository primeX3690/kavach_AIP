"""DEV/DEMO ONLY: seeds one user per force/agency with random passwords (printed once). Never ship to a real deployment."""
import secrets
from typing import Dict, Tuple

from .auth.identity import UserStore

DEMO_ROLES = [
    ("navy_analyst", {"ANALYST"}, "RESTRICTED", set(), {"NAVY"}),
    ("army_analyst", {"ANALYST"}, "RESTRICTED", set(), {"ARMY"}),
    ("iaf_analyst", {"ANALYST"}, "SECRET", set(), {"IAF"}),
    ("intel_analyst", {"ANALYST"}, "SECRET", {"SIGINT"}, {"INTEL", "NAVY", "IAF", "ARMY"}),
    ("joint_commander", {"COMMANDER"}, "SECRET", {"SIGINT"}, {"JOINT"}),
    ("duty_officer", {"DUTY_OFFICER"}, "SECRET", set(), {"JOINT"}),
    ("auditor", {"AUDITOR"}, "RESTRICTED", set(), set()),
]


def seed_demo_users(users: UserStore) -> Dict[str, Tuple[str, str]]:
    creds = {}
    for name, roles, clr, comp, units in DEMO_ROLES:
        pw = secrets.token_urlsafe(9)
        creds[name] = (pw, users.add(name, pw, roles, clr, comp, units))
    return creds
