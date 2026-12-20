"""Exercise the pre-workday database, interrupted upgrade and independent restore."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from state import StateStore


MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def copy_database(src, dest):
    with closing(sqlite3.connect(src)) as before, closing(sqlite3.connect(dest)) as after:
        before.backup(after)
        assert after.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not after.execute("PRAGMA foreign_key_check").fetchall()


def test_old_cancellation_survives_interrupted_migrations_and_restored_snapshot(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    interrupted = tmp_path / "interrupted"
    interrupted.mkdir()
    for migration in MIGRATIONS.glob("*.sql"):
        version = int(migration.name[:4])
        sql = migration.read_text()
        if version <= 10:
            (old / migration.name).write_text(sql)
        if version == 12:
            sql += "\nINSERT INTO missing_table VALUES (1);"
        (interrupted / migration.name).write_text(sql)
    before = tmp_path / "original.db"
    original = StateStore(before, migrations_dir=old)
    original.create_project("demo", "/repo/demo", "main")
    original.create_task("t1", "demo", "Sample", "a" * 40,
                         contract={"contract_version": "1", "task_id": "t1"})
    action = dict(idempotency_key="owner-stop", request_sha256="a" * 64)
    receipt = original.request_cancellation("t1", **action)
    assert receipt["status"] == "pending"
    events = original.list_events()
    path = tmp_path / "upgrade.db"
    copy_database(before, path)

    with pytest.raises(sqlite3.OperationalError, match="missing_table"):
        StateStore(path, migrations_dir=interrupted)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 11
        assert db.execute("SELECT count(*) FROM drive_incidents").fetchone()[0] == 0
        assert db.execute("SELECT name FROM sqlite_master WHERE name='budget_reservations'").fetchone() is None

    for _ in range(2):
        upgraded = StateStore(path)
        assert upgraded.list_events() == events
        assert upgraded.list_cancellations("t1") == original.list_cancellations("t1")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] >= 13
        for table in ("drive_incidents", "budget_reservations", "revision_withdrawals"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    recovered = tmp_path / "restored.db"
    copy_database(path, recovered)
    restored = StateStore(recovered)
    replay = restored.request_cancellation("t1", **action)
    assert replay["replayed"] and replay["event_sequence"] == receipt["event_sequence"]
    assert restored.list_events() == events
    assert restored.reconcile_cancellations("t1")[0]["status"] == "applied"
    assert not restored.reconcile_cancellations("t1")
    assert restored.list_cancellations("t1")[0]["status"] == "applied"
    assert original.list_events() == events == upgraded.list_events()
    assert original.list_cancellations("t1")[0]["status"] == "pending"
    with closing(sqlite3.connect(before)) as db:
        assert db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 10
