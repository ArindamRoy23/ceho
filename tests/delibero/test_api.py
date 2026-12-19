"""Browser-facing Delibero Topics API contracts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from delibero.access import PresentedPrincipal
from delibero.api.app import create_app
from delibero.api.types import ProjectAccess
from delibero.api.upstream import UpstreamUnavailable
from delibero.utils.qdrant.transport import QdrantHttpResponse
from fastapi.testclient import TestClient
from sqlalchemy import Engine

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
TOPIC = str(uuid4())
OTHER_TOPIC = str(uuid4())
SENTENCE = "s0001"
MEMORY = "11111111-1111-5111-8111-111111111111"
CHUNK = "22222222-2222-5222-8222-222222222222"
AUTH = {"Authorization": "Bearer valid"}
DOC = {
    "head": "b0001",
    "blocks": {
        "b0001": {
            "prev": None,
            "next": None,
            "sentence_head": SENTENCE,
            "created_at": NOW.isoformat(),
            "updated_at": NOW.isoformat(),
        }
    },
    "sentences": {
        SENTENCE: {
            "block_id": "b0001",
            "markdown": "The garden opens.",
            "prev": None,
            "next": None,
            "citations": [{"kind": "session_memory", "id": MEMORY}],
            "created_at": NOW.isoformat(),
            "updated_at": NOW.isoformat(),
        }
    },
}


class _Identity:
    def __init__(self) -> None:
        self.member = True
        self.removed = False
        self.login_result: Mapping[str, object] | None = {
            "credential": "valid",
            "expires_at": "2099-01-01T00:00:00Z",
            "user_id": 7,
            "tenant_id": 1,
        }
        self.login_error: Exception | None = None
        self.auth_error: Exception | None = None
        self.audio_clip: tuple[bytes, str] | None = (b"clip-bytes", "audio/wav")
        self.audio_error: Exception | None = None
        self.audio_calls: list[tuple[str, str, str, int, int]] = []
        self.seen_passwords: list[str] = []

    def authenticate(self, token: str) -> PresentedPrincipal | None:
        if self.auth_error is not None:
            raise self.auth_error
        if token != "valid":
            return None
        return PresentedPrincipal(
            tenant_id="1",
            hot_user_id="7",
            project_memberships={"10": self.member, "11": False},
            removed=self.removed,
        )

    def projects(self, token: str, principal: PresentedPrincipal) -> list[ProjectAccess]:
        _ = token
        return [ProjectAccess("10", "Garden"), ProjectAccess("11", "Hidden")]

    def speaker_names(
        self, token: str, principal: PresentedPrincipal, project_id: str
    ) -> Mapping[str, str]:
        _ = token, principal, project_id
        return {"22": "Rae"}

    def login(self, email: str, password: str) -> Mapping[str, object] | None:
        self.seen_passwords.append(password)
        if self.login_error is not None:
            raise self.login_error
        return self.login_result

    def read_audio(
        self,
        token: str,
        tenant_id: str,
        session_id: str,
        media_object_id: str,
        start_ms: int,
        end_ms: int,
    ) -> tuple[bytes, str] | None:
        self.audio_calls.append((tenant_id, session_id, media_object_id, start_ms, end_ms))
        if self.audio_error is not None:
            raise self.audio_error
        return self.audio_clip


class _Qdrant:
    def __init__(self) -> None:
        self.memories = {
            MEMORY: {
                "tenant_id": "1",
                "project_id": "10",
                "kind": "session",
                "ready": True,
                "text": "A garden proposal",
                "chunk_id": CHUNK,
                "turns": [{"session_id": "3", "turn_id": "4"}],
            }
        }
        self.chunks = {
            CHUNK: {
                "tenant_id": "1",
                "project_id": "10",
                "session_id": "3",
                "speaker_id": "22",
                "turns": [{"session_id": "3", "turn_id": "4"}],
                "quote": "We planted native herbs.",
                "start_at": NOW.isoformat(),
                "end_at": NOW.isoformat(),
                "media_object_id": "8",
                "media_start_offset_ms": 100,
                "media_end_offset_ms": 900,
                "ready": True,
            }
        }
        self.fail = False

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantHttpResponse:
        if self.fail:
            return QdrantHttpResponse(503, False, "unavailable", None)
        if path.endswith("/points/scroll"):
            return QdrantHttpResponse(200, True, "", {"result": {"points": self._scroll(body)}})
        store = self.memories if "/memories/" in path else self.chunks
        identifiers = body.get("ids", [])
        keys = identifiers if isinstance(identifiers, list) else []
        rows = [{"id": key, "payload": dict(store[str(key)])} for key in keys if str(key) in store]
        return QdrantHttpResponse(200, True, "", {"result": rows})

    def _scroll(self, body: Mapping[str, object]) -> list[dict[str, object]]:
        wanted = _filter_values(body.get("filter"))
        matched: list[dict[str, object]] = []
        for point_id, payload in self.chunks.items():
            if _chunk_matches(payload, wanted):
                matched.append({"id": point_id, "payload": dict(payload)})
        return matched


class _Engine:
    def __init__(self) -> None:
        self.projects = {"10": {"tenant_id": "1", "latest_bus_msg_id": 20}}
        self.topics = {
            TOPIC: {
                "project_id": "10",
                "tenant_id": "1",
                "subject": "Garden",
                "origin": "user",
                "document": DOC,
                "updated_at": NOW,
            }
        }
        self.fingerprint = 15

    def connect(self) -> _Connection:
        return _Connection(self)


class _Connection:
    def __init__(self, engine: _Engine) -> None:
        self.engine = engine

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, query: Any, params: Mapping[str, object] | None = None) -> _Result:
        statement = " ".join(str(query).split())
        values = dict(params or {})
        if "FROM delibero.project" in statement and "latest_bus_msg_id" in statement:
            project = self.engine.projects.get(str(values.get("project_id")))
            if project is None:
                return _Result([])
            return _Result([(project["tenant_id"], project["latest_bus_msg_id"])])
        if "FROM delibero.project" in statement and "tenant_id" in statement:
            if "WHERE tenant_id" in statement:
                project_rows: list[tuple[object, ...]] = [
                    (project_id,)
                    for project_id, project in self.engine.projects.items()
                    if project["tenant_id"] == str(values.get("tenant_id"))
                ]
                return _Result(project_rows)
            project = self.engine.projects.get(str(values.get("project_id")))
            return _Result([] if project is None else [(project["tenant_id"],)])
        if "FROM delibero_topic.project_mode" in statement:
            return _Result([])
        if "FROM delibero_topic.topic_run" in statement:
            return _Result([(self.engine.fingerprint,)])
        if "FROM delibero.ingest_run" in statement:
            return _Result([])
        if "FROM delibero_topic.topic" in statement and "ORDER BY updated_at" in statement:
            topic_rows: list[tuple[object, ...]] = [
                (topic_id, topic["subject"], topic["updated_at"])
                for topic_id, topic in self.engine.topics.items()
                if topic["project_id"] == str(values.get("project_id"))
            ]
            topic_rows.sort(key=lambda row: str(row[2]), reverse=True)
            return _Result(topic_rows)
        if "FROM delibero_topic.topic" in statement:
            topic_id = str(values.get("topic_id", ""))
            topic = self.engine.topics.get(topic_id)
            if topic is None or topic["project_id"] != str(values.get("project_id")):
                return _Result([])
            if "document" in statement:
                return _Result(
                    [
                        (
                            topic_id,
                            topic["tenant_id"],
                            topic["subject"],
                            topic["origin"],
                            topic["document"],
                            1,
                            1,
                        )
                    ]
                )
            return _Result([(topic_id, topic["subject"], topic["origin"])])
        return _Result([])


class _Result:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self.rows = rows

    def one_or_none(self) -> Any:
        if not self.rows:
            return None
        return _Row(self.rows[0])

    def all(self) -> list[Any]:
        return [_Row(row) for row in self.rows]

    def scalar_one_or_none(self) -> object | None:
        return self.rows[0][0] if self.rows else None

    def scalars(self) -> list[object]:
        return [row[0] for row in self.rows]


class _Row:
    def __init__(self, row: tuple[object, ...]) -> None:
        self._row = row
        names = (
            "id",
            "tenant_id",
            "subject",
            "origin",
            "document",
            "block_high",
            "sentence_high",
        )
        for index, name in enumerate(names):
            setattr(self, name, row[index] if index < len(row) else None)
        if len(row) == 1:
            self.tenant_id = row[0]
            self.project_id = row[0]
        if len(row) == 2:
            self.tenant_id = row[0]
            self.latest_bus_msg_id = row[1]
        if len(row) == 3:
            self.id = row[0]
            self.subject = row[1]
            self.updated_at = row[2]
            self.origin = row[2]

    def __iter__(self):
        return iter(self._row)

    def __getitem__(self, index: int) -> object:
        return self._row[index]


def _filter_values(raw: object) -> dict[str, object]:
    values: dict[str, object] = {}
    if not isinstance(raw, Mapping):
        return values
    must = raw.get("must")
    if not isinstance(must, list):
        return values
    for item in must:
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            match = item.get("match")
            if isinstance(match, Mapping):
                values[str(item["key"])] = match.get("value")
    return values


def _chunk_matches(payload: Mapping[str, object], wanted: Mapping[str, object]) -> bool:
    for key, value in wanted.items():
        if key == "turns[].session_id":
            turns = payload.get("turns")
            if not isinstance(turns, list) or not any(
                isinstance(turn, Mapping) and turn.get("session_id") == value for turn in turns
            ):
                return False
            continue
        if key == "turns[].turn_id":
            turns = payload.get("turns")
            if not isinstance(turns, list) or not any(
                isinstance(turn, Mapping) and str(turn.get("turn_id")) == str(value)
                for turn in turns
            ):
                return False
            continue
        if payload.get(key) != value:
            return False
    return True


def _client() -> tuple[TestClient, _Identity, _Qdrant, _Engine]:
    identity = _Identity()
    qdrant = _Qdrant()
    engine = _Engine()
    app = create_app(engine=cast(Engine, engine), identity=identity, qdrant=qdrant)
    return TestClient(app), identity, qdrant, engine


def test_login_forwards_to_ceho_and_does_not_echo_the_password() -> None:
    client, identity, _, _ = _client()

    response = client.post(
        "/api/delibero/login",
        json={"email": "reader@example.com", "password": "secret"},
    )

    assert response.status_code == 200
    assert response.json()["credential"] == "valid"
    assert "secret" not in response.text
    assert identity.seen_passwords == ["secret"]
    assert response.headers["cache-control"] == "private, no-store"


def test_rejected_login_is_a_safe_sign_in_error() -> None:
    client, identity, _, _ = _client()
    identity.login_result = None

    response = client.post(
        "/api/delibero/login",
        json={"email": "reader@example.com", "password": "wrong"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "login rejected"}


def test_login_upstream_failure_is_unavailable() -> None:
    client, identity, _, _ = _client()
    identity.login_error = UpstreamUnavailable("down")

    response = client.post(
        "/api/delibero/login",
        json={"email": "reader@example.com", "password": "secret"},
    )

    assert response.status_code == 503
    assert "secret" not in response.text


def test_project_listing_returns_only_accessible_projects() -> None:
    client, _, _, _ = _client()

    response = client.get("/api/delibero/projects", headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {"projects": [{"project_id": "10", "name": "Garden"}]}
    assert response.headers["cache-control"] == "private, no-store"


def test_missing_bearer_is_unauthorized() -> None:
    client, _, _, _ = _client()

    response = client.get("/api/delibero/projects")

    assert response.status_code == 401


def test_expired_or_unknown_credential_is_unauthorized() -> None:
    client, _, _, _ = _client()

    response = client.get("/api/delibero/projects", headers={"Authorization": "Bearer expired"})

    assert response.status_code == 401


def test_topic_list_is_newest_first() -> None:
    client, _, _, engine = _client()
    engine.topics[OTHER_TOPIC] = {
        "project_id": "10",
        "tenant_id": "1",
        "subject": "Later",
        "origin": "user",
        "document": DOC,
        "updated_at": datetime(2026, 12, 18, 10, 0, tzinfo=UTC),
    }

    response = client.get("/api/delibero/projects/10/topics", headers=AUTH)

    assert response.status_code == 200
    subjects = [row["subject"] for row in response.json()["topics"]]
    assert subjects == ["Later", "Garden"]
    assert response.json()["topics"][0]["updated_at"].endswith(("Z", "+00:00"))


def test_report_includes_speaker_names_and_behind() -> None:
    client, _, _, _ = _client()

    response = client.get(f"/api/delibero/projects/10/topics/{TOPIC}", headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["behind"] is True
    assert body["speaker_names"] == {"22": "Rae"}
    assert body["document"]["sentences"][SENTENCE]["markdown"] == "The garden opens."


def test_denied_and_unknown_projects_share_the_same_404() -> None:
    client, _, _, _ = _client()

    denied = client.get(f"/api/delibero/projects/11/topics/{TOPIC}", headers=AUTH)
    missing = client.get("/api/delibero/projects/11/topics/nope", headers=AUTH)

    assert denied.status_code == missing.status_code == 404
    assert denied.json() == missing.json() == {"detail": "not found"}


def test_cross_project_topic_id_is_not_found() -> None:
    client, _, _, engine = _client()
    engine.projects["11"] = {"tenant_id": "1", "latest_bus_msg_id": 20}
    engine.topics[OTHER_TOPIC] = {
        "project_id": "11",
        "tenant_id": "1",
        "subject": "Other",
        "origin": "user",
        "document": DOC,
        "updated_at": NOW,
    }
    identity_member = client.get(f"/api/delibero/projects/10/topics/{OTHER_TOPIC}", headers=AUTH)

    assert identity_member.status_code == 404
    assert identity_member.json() == {"detail": "not found"}


def test_membership_removed_between_reads_denies_the_next_read() -> None:
    client, identity, _, _ = _client()
    first = client.get(f"/api/delibero/projects/10/topics/{TOPIC}", headers=AUTH)
    identity.member = False

    second = client.get(f"/api/delibero/projects/10/topics/{TOPIC}", headers=AUTH)

    assert first.status_code == 200
    assert second.status_code == 404
    assert second.json() == {"detail": "not found"}


def test_citations_resolve_ready_memory_and_turns() -> None:
    client, _, _, _ = _client()

    response = client.get(
        f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/citations",
        headers=AUTH,
    )

    assert response.status_code == 200
    assert response.json()["citations"][0]["memory"] == "A garden proposal"
    assert response.json()["citations"][0]["turns"][0]["quote"] == "We planted native herbs."


def test_citation_upstream_failure_is_unavailable() -> None:
    client, _, qdrant, _ = _client()
    qdrant.fail = True

    response = client.get(
        f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/citations",
        headers=AUTH,
    )

    assert response.status_code == 503


def test_audio_rechecks_support_and_returns_bytes_without_a_redirect() -> None:
    client, identity, _, _ = _client()
    path = f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/sessions/3/turns/4/audio"

    response = client.get(path, headers=AUTH)

    assert response.status_code == 200
    assert response.content == b"clip-bytes"
    assert response.headers["content-type"].startswith("audio/")
    assert response.headers.get("location") is None
    assert identity.audio_calls == [("1", "3", "8", 100, 900)]


def test_missing_audio_is_not_found_and_does_not_hide_the_citation() -> None:
    client, identity, _, _ = _client()
    identity.audio_clip = None
    path = f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/sessions/3/turns/4/audio"

    audio = client.get(path, headers=AUTH)
    citations = client.get(
        f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/citations",
        headers=AUTH,
    )

    assert audio.status_code == 404
    assert citations.status_code == 200
    assert citations.json()["citations"][0]["turns"][0]["quote"] == "We planted native herbs."


def test_audio_is_denied_after_membership_is_removed() -> None:
    client, identity, _, _ = _client()
    identity.member = False
    path = f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/sessions/3/turns/4/audio"

    response = client.get(path, headers=AUTH)

    assert response.status_code == 404
    assert identity.audio_calls == []


def test_identity_upstream_failure_is_unavailable() -> None:
    client, identity, _, _ = _client()
    identity.auth_error = UpstreamUnavailable("down")

    response = client.get("/api/delibero/projects", headers=AUTH)

    assert response.status_code == 503


def test_removed_principal_cannot_list_projects() -> None:
    client, identity, _, _ = _client()
    identity.removed = True

    response = client.get("/api/delibero/projects", headers=AUTH)

    assert response.status_code == 404
    assert response.json() == {"detail": "not found"}


def test_missing_recording_is_not_advertised_as_playable() -> None:
    client, identity, _, _ = _client()
    identity.audio_clip = None

    response = client.get(
        f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/citations",
        headers=AUTH,
    )

    citation = response.json()["citations"][0]
    assert citation["memory"] == "A garden proposal"
    assert citation["turns"][0]["audio_available"] is False


def test_audio_upstream_failure_keeps_citation_text_readable() -> None:
    client, identity, _, _ = _client()
    identity.audio_error = UpstreamUnavailable("down")

    response = client.get(
        f"/api/delibero/projects/10/topics/{TOPIC}/sentences/{SENTENCE}/citations",
        headers=AUTH,
    )

    assert response.status_code == 200
    citation = response.json()["citations"][0]
    assert citation["memory"] == "A garden proposal"
    assert citation["turns"][0]["audio_available"] is False
