"""Server-to-server calls to CEHO's verified Delibero presentation API."""

from __future__ import annotations

import json
from collections.abc import Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from delibero.access import PresentedPrincipal
from delibero.api.types import ProjectAccess
from delibero.logging import get_logger

logger = get_logger(__name__)


class UpstreamUnavailable(Exception):
    """CEHO is unavailable or returned an invalid response."""


class CehoClient:
    """Use CEHO as the authority for login, membership, speaker names, and media."""

    def __init__(self, base_url: str, *, timeout_seconds: float = 10) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def login(self, email: str, password: str) -> Mapping[str, object] | None:
        status, body = self._json("POST", "/login", {"email": email, "password": password})
        if status == 401:
            logger.info("login rejected")
            return None
        if status >= 500 or status >= 300:
            raise UpstreamUnavailable("login service unavailable")
        logger.info("login forwarded")
        return body

    def authenticate(self, token: str) -> PresentedPrincipal | None:
        status, body = self._json("GET", "/internal/presentation", token=token)
        if status == 401:
            return None
        if status >= 300:
            raise UpstreamUnavailable("identity service unavailable")
        user = body.get("user_id")
        tenant = body.get("tenant_id")
        memberships = body.get("project_memberships")
        removed = body.get("removed", False)
        if (
            not isinstance(user, (str, int))
            or not isinstance(tenant, (str, int))
            or not isinstance(memberships, dict)
        ):
            raise UpstreamUnavailable("identity response is invalid")
        if not all(
            isinstance(key, str) and isinstance(member, bool) for key, member in memberships.items()
        ):
            raise UpstreamUnavailable("identity response is invalid")
        if not isinstance(removed, bool):
            raise UpstreamUnavailable("identity response is invalid")
        logger.debug("identity verified", user_id=str(user), tenant_id=str(tenant))
        return PresentedPrincipal(str(tenant), str(user), memberships, removed)

    def projects(self, token: str, principal: PresentedPrincipal) -> list[ProjectAccess]:
        status, body = self._json("GET", "/internal/projects", token=token)
        if status >= 300:
            raise UpstreamUnavailable("project listing unavailable")
        rows = body.get("projects")
        if not isinstance(rows, list):
            raise UpstreamUnavailable("project listing is invalid")
        projects: list[ProjectAccess] = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise UpstreamUnavailable("project listing is invalid")
            project_id, name = row.get("project_id"), row.get("name")
            if not isinstance(project_id, (str, int)) or not isinstance(name, str):
                raise UpstreamUnavailable("project listing is invalid")
            if principal.project_memberships.get(str(project_id)) is True:
                projects.append(ProjectAccess(str(project_id), name))
        return projects

    def speaker_names(
        self, token: str, principal: PresentedPrincipal, project_id: str
    ) -> Mapping[str, str]:
        _ = principal
        status, body = self._json(
            "GET",
            f"/internal/projects/{project_id}/speakers",
            token=token,
        )
        names = body.get("speaker_names")
        if status >= 300 or not isinstance(names, dict):
            raise UpstreamUnavailable("speaker lookup unavailable")
        return {str(key): value for key, value in names.items() if isinstance(value, str)}

    def read_audio(
        self,
        token: str,
        tenant_id: str,
        session_id: str,
        media_object_id: str,
        start_ms: int,
        end_ms: int,
    ) -> tuple[bytes, str] | None:
        _ = tenant_id
        query = urlencode({"start_ms": start_ms, "end_ms": end_ms})
        path = f"/internal/sessions/{session_id}/media/{media_object_id}?{query}"
        status, body, content_type = self._bytes(path, token)
        if status == 404:
            logger.debug("audio clip missing", session_id=session_id)
            return None
        if status >= 300:
            raise UpstreamUnavailable("audio service unavailable")
        logger.debug("audio clip read", session_id=session_id, byte_count=len(body))
        return body, content_type

    def _json(
        self,
        method: str,
        path: str,
        payload: Mapping[str, object] | None = None,
        *,
        token: str | None = None,
    ) -> tuple[int, Mapping[str, object]]:
        headers = {"Accept": "application/json"}
        body = None if payload is None else json.dumps(payload).encode()
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(self._base + path, data=body, method=method, headers=headers)
        try:
            with urlopen(request, timeout=self._timeout) as response:
                raw, status = response.read(), int(response.status)
        except HTTPError as error:
            raw, status = error.read(), int(error.code)
        except (URLError, TimeoutError) as error:
            logger.error(
                "ceho request failed", method=method, path=path, error=type(error).__name__
            )
            raise UpstreamUnavailable("CEHO request failed") from error
        logger.debug("ceho request finished", method=method, path=path, status_code=status)
        return status, _json_object(raw)

    def _bytes(self, path: str, token: str) -> tuple[int, bytes, str]:
        request = Request(
            self._base + path,
            method="GET",
            headers={"Authorization": f"Bearer {token}", "Accept": "audio/*"},
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                content_type = response.headers.get_content_type()
                return int(response.status), response.read(), content_type
        except HTTPError as error:
            return int(error.code), error.read(), "application/octet-stream"
        except (URLError, TimeoutError) as error:
            logger.error("ceho audio request failed", error=type(error).__name__)
            raise UpstreamUnavailable("audio request failed") from error


def _json_object(raw: bytes) -> Mapping[str, object]:
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, Mapping) else {}
