from __future__ import annotations

import json
import sqlite3

import pytest

import app.db.connection as connection
from app.config import settings
from app.nlsql import sql_executor
from app.nlsql.sql_guard import guard_sql


def test_write_blocked_by_default():
    result = guard_sql("INSERT INTO refund_applications (application_id) VALUES ('RA-1')")
    assert not result.ok
    assert result.reason == "write_disabled"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO refund_applications (application_id) VALUES ('RA-1')",
        "UPDATE refund_applications SET amount = 2 WHERE application_id = 'RA-1'",
        "DELETE FROM refund_applications WHERE application_id = 'RA-1'",
    ],
)
def test_dml_allowed_when_write_enabled(sql):
    result = guard_sql(sql, allow_write=True)
    assert result.ok, result.detail


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE evil (id INT)",
        "DROP TABLE refund_applications",
        "ALTER TABLE refund_applications ADD COLUMN evil TEXT",
    ],
)
def test_ddl_rejected_even_when_write_enabled(sql):
    assert not guard_sql(sql, allow_write=True).ok


def test_cross_database_write_rejected():
    result = guard_sql("DELETE FROM other_db.refund_applications", allow_write=True)
    assert not result.ok
    assert result.reason == "cross_database"


@pytest.fixture()
def sqlite_env(tmp_path, monkeypatch):
    db = tmp_path / "write.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE refund_applications (application_id TEXT PRIMARY KEY, amount REAL)")
    conn.commit()
    conn.close()

    monkeypatch.setattr(connection, "DB_PATH", db)
    monkeypatch.setattr(connection, "IS_PLATFORM_DB", False)
    monkeypatch.setattr(settings, "db_driver", "sqlite")
    monkeypatch.setattr(settings, "sql_write_enabled", True)
    monkeypatch.setattr(settings, "sql_write_max_affected_rows", 2)
    monkeypatch.setenv("NL2SQL_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("NL2SQL_SNAPSHOT_DIR", str(tmp_path / "snapshots"))
    return db


def _count(db) -> int:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM refund_applications").fetchone()[0]
    finally:
        conn.close()


def test_insert_commits_and_audits(sqlite_env, tmp_path):
    result = sql_executor.run_write_sql(
        "INSERT INTO refund_applications (application_id, amount) VALUES ('RA-1', 10)", confirm=True
    )
    assert result["affected_rows"] == 1
    assert _count(sqlite_env) == 1

    log = tmp_path / "audit" / "sql_writes.jsonl"
    record = json.loads(log.read_text(encoding="utf-8").strip())
    assert record["status"] == "ok"
    assert record["affected_rows"] == 1


def test_over_limit_rolls_back(sqlite_env):
    with pytest.raises(sql_executor.SQLExecutionError) as exc:
        sql_executor.run_write_sql(
            "INSERT INTO refund_applications (application_id) VALUES ('RA-1'), ('RA-2'), ('RA-3')", confirm=True
        )
    assert exc.value.reason == "execution_error"
    assert _count(sqlite_env) == 0


def test_write_requires_confirm(sqlite_env):
    with pytest.raises(sql_executor.SQLExecutionError) as exc:
        sql_executor.run_write_sql("INSERT INTO refund_applications (application_id) VALUES ('RA-1')")
    assert exc.value.reason == "write_not_confirmed"


def test_write_requires_global_switch(sqlite_env, monkeypatch):
    monkeypatch.setattr(settings, "sql_write_enabled", False)
    with pytest.raises(sql_executor.SQLExecutionError) as exc:
        sql_executor.run_write_sql("INSERT INTO refund_applications (application_id) VALUES ('RA-1')", confirm=True)
    assert exc.value.reason == "write_disabled"


def _amount(db, application_id='RA-1'):
    conn = sqlite3.connect(db)
    try:
        row = conn.execute("SELECT amount FROM refund_applications WHERE application_id = ?", (application_id,)).fetchone()
        return None if row is None else row[0]
    finally:
        conn.close()


def test_update_rollback_restores_old_value(sqlite_env):
    sql_executor.run_write_sql(
        "INSERT INTO refund_applications (application_id, amount) VALUES ('RA-1', 10)", confirm=True
    )
    result = sql_executor.run_write_sql(
        "UPDATE refund_applications SET amount = 99 WHERE application_id = 'RA-1'", confirm=True
    )
    assert result["rollback_available"] is True
    assert _amount(sqlite_env) == 99

    rollback = sql_executor.run_rollback_sql(result["audit_id"], confirm=True)
    assert rollback["restored_rows"] == 1
    assert _amount(sqlite_env) == 10


def test_delete_rollback_restores_row(sqlite_env):
    sql_executor.run_write_sql(
        "INSERT INTO refund_applications (application_id, amount) VALUES ('RA-1', 10)", confirm=True
    )
    result = sql_executor.run_write_sql("DELETE FROM refund_applications WHERE application_id = 'RA-1'", confirm=True)
    assert _count(sqlite_env) == 0

    sql_executor.run_rollback_sql(result["audit_id"], confirm=True)
    assert _count(sqlite_env) == 1
    assert _amount(sqlite_env) == 10


def test_update_over_limit_rejected_before_write(sqlite_env):
    conn = sqlite3.connect(sqlite_env)
    conn.executemany(
        "INSERT INTO refund_applications (application_id, amount) VALUES (?, ?)",
        [('RA-1', 10), ('RA-2', 20), ('RA-3', 30)],
    )
    conn.commit()
    conn.close()

    with pytest.raises(sql_executor.SQLExecutionError) as exc:
        sql_executor.run_write_sql("UPDATE refund_applications SET amount = 0", confirm=True)
    assert exc.value.reason == "too_many_rows"
    assert _amount(sqlite_env) == 10


def test_rollback_requires_confirm(sqlite_env):
    sql_executor.run_write_sql(
        "INSERT INTO refund_applications (application_id, amount) VALUES ('RA-1', 10)", confirm=True
    )
    result = sql_executor.run_write_sql(
        "UPDATE refund_applications SET amount = 99 WHERE application_id = 'RA-1'", confirm=True
    )
    with pytest.raises(sql_executor.SQLExecutionError) as exc:
        sql_executor.run_rollback_sql(result["audit_id"])
    assert exc.value.reason == "write_not_confirmed"
