"""Internal routes for identity, names, and clips."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from ceho.hot.auth import LoginAccount, authenticate
from ceho.hot.server import create_app
from ceho.models import MediaObject, SessionSpeaker, Speaker, User
from tests.conftest import ActiveSession, as_table
from tests.hot.test_login import _HASHER, _NOW, _PASSWORD, _SECRET, _settings

_STARTED = datetime(2026, 10, 31, 9, 0, tzinfo=UTC)


class _Accounts:
    def __init__(self, user_id: int, tenant_id: int) -> None:
        self.user_id = user_id
        self.tenant_id = tenant_id

    def find_by_email(self, email: str) -> tuple[LoginAccount, ...]:
        if email != "ada@example.com":
            return ()
        return (
            LoginAccount(
                user_id=self.user_id,
                tenant_id=self.tenant_id,
                password_hash=_HASHER.hash(_PASSWORD),
            ),
        )


class _Storage:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects

    def object_uri(self, key: str) -> str:
        return f"s3://ceho-media/{key}"

    def read_object(self, storage_uri: str) -> bytes:
        if storage_uri in self.objects:
            return self.objects[storage_uri]
        key = storage_uri.removeprefix("s3://ceho-media/")
        return self.objects[key]


def _token(user_id: int, tenant_id: int) -> str:
    issued = authenticate(
        _Accounts(user_id, tenant_id),
        "ada@example.com",
        _PASSWORD,
        secret=_SECRET,
        now=_NOW,
        ttl_seconds=900,
    )
    return issued.credential


def _client(
    active: ActiveSession,
    *,
    user_id: int,
    storage: _Storage | None = None,
) -> TestClient:
    app = create_app(
        _settings(),
        engine=active.engine,
        login_accounts=_Accounts(user_id, active.tenant_id),
        now=lambda: _NOW,
    )
    if storage is not None:
        app.state.object_storage = storage
    return TestClient(app)


def _seed_user(active: ActiveSession) -> int:
    users = as_table(User)
    with active.engine.begin() as connection:
        user_id = connection.execute(
            users.insert()
            .values(
                tenant_id=active.tenant_id,
                email="ada@example.com",
                display_name="Ada",
                password_hash=_HASHER.hash(_PASSWORD),
            )
            .returning(users.c.user_id)
        ).scalar_one()
    return int(user_id)


@pytest.fixture
def seeded_user(active_session: ActiveSession) -> Iterator[int]:
    user_id = _seed_user(active_session)
    try:
        yield user_id
    finally:
        with active_session.engine.begin() as connection:
            connection.execute(
                as_table(SessionSpeaker)
                .delete()
                .where(as_table(SessionSpeaker).c.tenant_id == active_session.tenant_id)
            )
            connection.execute(
                as_table(Speaker)
                .delete()
                .where(as_table(Speaker).c.tenant_id == active_session.tenant_id)
            )
            connection.execute(
                as_table(User)
                .delete()
                .where(as_table(User).c.tenant_id == active_session.tenant_id)
            )


def test_presentation_lists_tenant_and_generic_channels(
    active_session: ActiveSession, seeded_user: int
) -> None:
    token = _token(seeded_user, active_session.tenant_id)
    with _client(active_session, user_id=seeded_user) as client:
        response = client.get(
            "/internal/presentation",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == seeded_user
    assert body["tenant_id"] == active_session.tenant_id
    assert body["project_memberships"][str(active_session.channel_id)] is True


def test_projects_return_channel_names(active_session: ActiveSession, seeded_user: int) -> None:
    token = _token(seeded_user, active_session.tenant_id)
    with _client(active_session, user_id=seeded_user) as client:
        response = client.get(
            "/internal/projects",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    names = {row["project_id"]: row["name"] for row in response.json()["projects"]}
    assert str(active_session.channel_id) in names


def test_speaker_names_include_only_linked_display_names(
    active_session: ActiveSession, seeded_user: int
) -> None:
    speakers = as_table(Speaker)
    session_speakers = as_table(SessionSpeaker)
    with active_session.engine.begin() as connection:
        speaker_id = connection.execute(
            speakers.insert()
            .values(tenant_id=active_session.tenant_id, display_name="Rae", user_id=seeded_user)
            .returning(speakers.c.speaker_id)
        ).scalar_one()
        linked = connection.execute(
            session_speakers.insert()
            .values(
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                speaker_id=speaker_id,
                label="speaker_0",
            )
            .returning(session_speakers.c.session_speaker_id)
        ).scalar_one()
        unlinked = connection.execute(
            session_speakers.insert()
            .values(
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                speaker_id=None,
                label="speaker_1",
            )
            .returning(session_speakers.c.session_speaker_id)
        ).scalar_one()
    token = _token(seeded_user, active_session.tenant_id)
    with _client(active_session, user_id=seeded_user) as client:
        response = client.get(
            f"/internal/projects/{active_session.channel_id}/speakers",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    names = response.json()["speaker_names"]
    assert names[str(linked)] == "Ada"
    assert str(unlinked) not in names


def test_audio_clip_returns_wav_bytes(active_session: ActiveSession, seeded_user: int) -> None:
    pcm = b"\x00\x01" * 16
    storage_uri = "s3://ceho-media/clip.pcm"
    media = as_table(MediaObject)
    with active_session.engine.begin() as connection:
        media_id = connection.execute(
            media.insert()
            .values(
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                storage_uri=storage_uri,
                content_type="audio/L16",
                codec="pcm_s16le",
                sample_rate_hz=8,
                channel_count=1,
                media_started_at=_STARTED,
                media_ended_at=_STARTED + timedelta(seconds=2),
                byte_length=len(pcm),
                checksum="sha256:test",
                write_status="complete",
            )
            .returning(media.c.media_object_id)
        ).scalar_one()
    token = _token(seeded_user, active_session.tenant_id)
    storage = _Storage({storage_uri: pcm, "clip.pcm": pcm})
    with _client(active_session, user_id=seeded_user, storage=storage) as client:
        response = client.get(
            f"/internal/sessions/{active_session.session_id}/media/{media_id}",
            params={"start_ms": 0, "end_ms": 1000},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/")
    assert response.content[:4] == b"RIFF"


def test_internal_routes_reject_a_missing_credential(active_session: ActiveSession) -> None:
    with _client(active_session, user_id=4) as client:
        response = client.get("/internal/presentation")

    assert response.status_code == 401


def test_foreign_session_audio_is_not_found(
    active_session: ActiveSession, seeded_user: int
) -> None:
    token = _token(seeded_user, active_session.tenant_id)
    with _client(active_session, user_id=seeded_user) as client:
        response = client.get(
            "/internal/sessions/999999/media/1",
            params={"start_ms": 0, "end_ms": 10},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 404
    assert response.json() == {"detail": "not found"}


def test_deleted_account_cannot_use_credential(active_session: ActiveSession) -> None:
    token = _token(99999999, active_session.tenant_id)
    with _client(active_session, user_id=99999999) as client:
        response = client.get(
            "/internal/presentation", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.status_code == 401


def test_account_removal_revokes_an_existing_credential(
    active_session: ActiveSession, seeded_user: int
) -> None:
    token = _token(seeded_user, active_session.tenant_id)
    headers = {"Authorization": f"Bearer {token}"}
    with _client(active_session, user_id=seeded_user) as client:
        before = client.get("/internal/presentation", headers=headers)
        with active_session.engine.begin() as connection:
            connection.execute(
                as_table(User).delete().where(as_table(User).c.user_id == seeded_user)
            )
        after = client.get("/internal/presentation", headers=headers)

    assert before.status_code == 200
    assert after.status_code == 401
