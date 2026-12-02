"""The presentation from hot is the only authority for a Delibero request."""

from __future__ import annotations

import pytest
from delibero.access import AccessDenied, Principal, require_project_member


def test_presented_project_member_passes_the_gate() -> None:
    principal = Principal(
        tenant_id="tenant-1",
        project_id="project-1",
        hot_user_id="7",
        member=True,
    )

    require_project_member(principal, tenant_id="tenant-1", project_id="project-1")


@pytest.mark.parametrize(
    "principal",
    [
        None,
        Principal(tenant_id="tenant-1", project_id="project-1", hot_user_id="", member=True),
        Principal(tenant_id="tenant-2", project_id="project-1", hot_user_id="7", member=True),
        Principal(tenant_id="tenant-1", project_id="project-2", hot_user_id="7", member=True),
        Principal(tenant_id="tenant-1", project_id="project-1", hot_user_id="7", member=False),
        Principal(
            tenant_id="tenant-1",
            project_id="project-1",
            hot_user_id="7",
            member=True,
            removed=True,
        ),
    ],
)
def test_missing_or_invalid_presentation_is_denied(principal: Principal | None) -> None:
    with pytest.raises(AccessDenied, match="access denied"):
        require_project_member(principal, tenant_id="tenant-1", project_id="project-1")
