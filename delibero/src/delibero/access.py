"""Authorize a request from the principal presentation hot already verified."""

from __future__ import annotations

from dataclasses import dataclass


class AccessDenied(PermissionError):
    """The caller cannot learn whether the requested resource exists."""


@dataclass(frozen=True)
class Principal:
    """The project-scoped identity the transport received from hot."""

    tenant_id: str
    project_id: str
    hot_user_id: str
    member: bool
    removed: bool = False


def require_project_member(
    principal: Principal | None,
    *,
    tenant_id: str,
    project_id: str,
) -> str:
    """Return the presented hot user id only for a current project member."""
    if (
        principal is None
        or not principal.tenant_id.strip()
        or not principal.project_id.strip()
        or not principal.hot_user_id.strip()
        or principal.tenant_id != tenant_id
        or principal.project_id != project_id
        or not principal.member
        or principal.removed
    ):
        raise AccessDenied("access denied")
    return principal.hot_user_id
