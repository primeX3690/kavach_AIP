"""DEV/DEMO ONLY: seeds one user per force/agency with random passwords (printed once). Never ship to a real deployment."""
import secrets
from typing import Dict, Tuple

from .auth.identity import UserStore

DEMO_ROLES = [
    ("navy_analyst", {"ANALYST"}, "RESTRICTED", set(), {"NAVY"}, "DEFENSE_MODE"),
    ("army_analyst", {"ANALYST"}, "RESTRICTED", set(), {"ARMY"}, "DEFENSE_MODE"),
    ("iaf_analyst", {"ANALYST"}, "SECRET", set(), {"IAF"}, "DEFENSE_MODE"),
    ("intel_analyst", {"ANALYST"}, "SECRET", {"SIGINT"}, {"INTEL", "NAVY", "IAF", "ARMY"}, "DEFENSE_MODE"),
    ("joint_commander", {"COMMANDER"}, "SECRET", {"SIGINT"}, {"JOINT"}, "DEFENSE_MODE"),
    ("duty_officer", {"DUTY_OFFICER"}, "SECRET", set(), {"JOINT"}, "DEFENSE_MODE"),
    ("police_analyst", {"ANALYST"}, "RESTRICTED", set(), {"ARMY", "INTEL"}, "CIVILIAN_SAFETY_MODE"),
    ("auditor", {"AUDITOR"}, "RESTRICTED", set(), set(), "DEFENSE_MODE"),
]


def seed_demo_users(users: UserStore) -> Dict[str, Tuple[str, str]]:
    creds = {}
    for name, roles, clr, comp, units, mode in DEMO_ROLES:
        pw = secrets.token_urlsafe(9)
        creds[name] = (pw, users.add(name, pw, roles, clr, comp, units, mode=mode))
    return creds
