ROLE_PERMISSIONS = {
    "ANALYST":         {"track:read", "entity:read", "event:read", "report:create", "action:request"},
    "SENSOR_OPERATOR": {"track:read", "entity:read", "event:read", "action:request"},
    "COMMANDER":       {"track:read", "entity:read", "event:read", "report:create", "action:request", "action:approve"},
    "DUTY_OFFICER":    {"track:read", "entity:read", "event:read", "action:approve"},
    "AUDITOR":         {"audit:read"},
    "SYS_ADMIN":       {"audit:read", "user:manage"},     # deliberately NO data-plane read access
}


def role_allows(roles, permission: str) -> bool:
    return any(permission in ROLE_PERMISSIONS.get(r, set()) for r in roles)
