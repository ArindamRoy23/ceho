"""Enforce project access strictly from the verified login presentation hot supplies.

Delibero owns no user table and no membership table. Every topic, Ask, and
vote handler runs this gate before touching any store. A missing presentation,
a tenant mismatch, a non-member, or a removed principal produces the exact
same denial response as a missing resource, with no document, quote, score,
or bus id in the body.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import wraps
from types import MappingProxyType
from typing import TypeVar

from delibero.logging import get_logger

logger = get_logger(__name__)

DENIAL_STATUS = 404
DENIAL_BODY: Mapping[str, str] = MappingProxyType({"detail": "not found"})
_GUARDED_ATTR = "_delibero_access_guarded"
_T = TypeVar("_T")


class AccessDenied(Exception):
    """Raised when the presented principal may not access the target project."""

    status_code = DENIAL_STATUS
    body = DENIAL_BODY


class ResourceNotFound(Exception):
    """Raised by a feature handler when a target object does not exist.

    Mapped to the exact same response shape as ``AccessDenied`` so callers
    cannot tell whether a hidden resource exists.
    """


@dataclass(frozen=True)
class DenialResponse:
    """Uniform denial / not-found response returned to callers."""

    status_code: int = DENIAL_STATUS
    body: Mapping[str, str] = field(default_factory=lambda: DENIAL_BODY)


@dataclass(frozen=True)
class PresentedPrincipal:
    """Verified identity presented by hot on one request.

    ``project_memberships`` maps hot project ids to whether this principal is
    currently a member of that project.
    """

    tenant_id: str
    hot_user_id: str
    project_memberships: Mapping[str, bool]
    removed: bool = False

    @classmethod
    def for_project(
        cls,
        *,
        tenant_id: str,
        project_id: str,
        hot_user_id: str,
        member: bool,
        removed: bool = False,
    ) -> PresentedPrincipal:
        """Build a presentation for one project membership claim."""
        cleaned_project = project_id.strip()
        memberships: dict[str, bool] = {cleaned_project: member} if cleaned_project else {}
        return cls(
            tenant_id=tenant_id,
            hot_user_id=hot_user_id,
            project_memberships=memberships,
            removed=removed,
        )


@dataclass(frozen=True)
class AuthorizedCaller:
    """Verified caller identity passed into a feature handler after the gate passes."""

    tenant_id: str
    project_id: str
    hot_user_id: str


def require_project_access(
    principal: PresentedPrincipal | None,
    *,
    tenant_id: str,
    project_id: str,
) -> AuthorizedCaller:
    """Verify the presentation for ``(tenant_id, project_id)`` or raise ``AccessDenied``.

    Must run before any store read or write. Never trusts identity or
    membership fields from a request body.
    """
    target_tenant = _clean(tenant_id)
    target_project = _clean(project_id)
    presented_user = _clean(principal.hot_user_id) if principal is not None else None
    presented_tenant = _clean(principal.tenant_id) if principal is not None else None

    if (
        principal is None
        or principal.removed
        or target_tenant is None
        or target_project is None
        or presented_user is None
        or presented_tenant is None
        or presented_tenant != target_tenant
        or principal.project_memberships.get(target_project) is not True
    ):
        logger.warning(
            "access denied",
            project_id=target_project or "",
            hot_user_id=presented_user or "",
        )
        raise AccessDenied("not found")

    logger.debug(
        "access granted",
        project_id=target_project,
        hot_user_id=presented_user,
    )
    return AuthorizedCaller(
        tenant_id=target_tenant,
        project_id=target_project,
        hot_user_id=presented_user,
    )


def guarded_entrypoint(
    handler: Callable[[AuthorizedCaller, Mapping[str, object]], _T],
) -> Callable[..., _T | DenialResponse]:
    """Wrap a topic, Ask, or vote handler so the access gate always runs first.

    Any ``hot_user_id``, ``tenant_id``, ``project_id``, or ``member`` keys in
    ``body`` are stripped before ``handler`` is invoked, and both
    ``AccessDenied`` and ``ResourceNotFound`` return the same ``DenialResponse``.
    """

    @wraps(handler)
    def wrapped(
        principal: PresentedPrincipal | None,
        *,
        tenant_id: str,
        project_id: str,
        body: Mapping[str, object] | None = None,
    ) -> _T | DenialResponse:
        try:
            caller = require_project_access(
                principal,
                tenant_id=tenant_id,
                project_id=project_id,
            )
        except AccessDenied:
            return DenialResponse()
        sanitized = _strip_identity_fields(body)
        try:
            return handler(caller, sanitized)
        except (AccessDenied, ResourceNotFound):
            return DenialResponse()

    setattr(wrapped, _GUARDED_ATTR, True)
    return wrapped


def assert_entrypoints_guarded(entrypoints: Iterable[object]) -> None:
    """Fail if any feature entrypoint bypasses ``guarded_entrypoint``."""
    for entrypoint in entrypoints:
        if not getattr(entrypoint, _GUARDED_ATTR, False):
            name = getattr(entrypoint, "__name__", repr(entrypoint))
            raise AssertionError(f"entrypoint {name} is not guarded by access gate")


def _strip_identity_fields(body: Mapping[str, object] | None) -> dict[str, object]:
    if body is None:
        return {}
    ignored = {"hot_user_id", "user_id", "tenant_id", "project_id", "member"}
    return {key: value for key, value in body.items() if key not in ignored}


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
