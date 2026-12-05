"""Triage roles, ordered: viewer < operator < approver < admin."""

from __future__ import annotations

from typing import Literal

Role = Literal["viewer", "operator", "approver", "admin"]
ROLE_ORDER: dict[str, int] = {"viewer": 0, "operator": 1, "approver": 2, "admin": 3}


def has_role(role: str | None, minimum: Role) -> bool:
    return role is not None and ROLE_ORDER.get(role, -1) >= ROLE_ORDER[minimum]
