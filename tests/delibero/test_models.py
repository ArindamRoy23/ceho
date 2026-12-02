"""Mapped shape of delibero.project. The revision must carry the same constraints."""

from __future__ import annotations

from delibero.models import FEATURE_SCHEMAS, SCHEMA, SCHEMAS, Base, Project
from sqlalchemy import CheckConstraint, Table


def test_project_is_the_only_mapped_table_and_it_lives_in_delibero() -> None:
    assert list(Base.metadata.tables) == ["delibero.project"]
    assert Project.__table__.schema == SCHEMA
    assert SCHEMAS == ("delibero", "delibero_topic", "delibero_ask", "delibero_vote")
    assert FEATURE_SCHEMAS == ("delibero_topic", "delibero_ask", "delibero_vote")


def test_project_primary_key_and_nullable_latest_bus_id() -> None:
    table = _project_table()
    assert [column.name for column in table.primary_key.columns] == ["project_id"]
    assert table.c.project_id.type.python_type is str
    assert table.c.tenant_id.nullable is False
    assert table.c.latest_bus_msg_id.nullable is True
    assert table.c.updated_at.nullable is False
    assert table.foreign_keys == set()


def test_project_rejects_blank_ids_and_has_no_producer_columns() -> None:
    table = _project_table()
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert checks["project_project_id_check"] == "btrim(project_id) <> ''"
    assert checks["project_tenant_id_check"] == "btrim(tenant_id) <> ''"
    forbidden = {"quote", "vector", "user", "user_id", "hot_user_id", "password"}
    assert forbidden.isdisjoint(table.c.keys())


def _project_table() -> Table:
    table = Project.__table__
    assert isinstance(table, Table)
    return table
