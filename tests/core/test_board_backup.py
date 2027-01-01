"""tld board backup: consistent SQLite backups, verification and safe restore."""
import copy
import hashlib
import json
import os
import sqlite3
import stat
from pathlib import Path
import subprocess
import sys

import pytest

from board_helpers import ask_doc
from conftest import FIXTURES, tld_cmd

from tld.board import backup as backup_mod
from tld.board.store import SCHEMA_VERSION, Store


def record(doc_id="f-running-ok--run--plan-f-running-ok"):
    docs = json.loads((FIXTURES / "board-records.json").read_text())
    return copy.deepcopy(next(d["data"] for d in docs if doc_id in (d["id"], d["data"]["project"])))


def seed(store):
    """Representative data in every table a migration must keep: a record with a
    dismissal and a report (payload + hash), an open ask and an answered ask,
    usage history, and a revoked session."""
    rec = "f-running-ok--run--plan-f-running-ok"
    store.set(rec, record(), None)
    store.dismiss(rec, 1)
    report_body = b"<html><body>synthetic report</body></html>"
    report = store.put_report(rec, report_body)
    open_ask = store.create_ask(ask_doc())
    answered = store.create_ask(ask_doc(title="Answered question"))
    store.answer_ask(answered["id"], {"SEC-1": "plan", "go": True})
    store.add_usage([{"kind": "five_hour", "resets_at": 2_000_000_000, "utilization": 0.3},
                     {"kind": "seven_day", "resets_at": 2_100_000_000, "utilization": 0.7}],
                    "final", "max", 5.0, now=1_900_000_000)
    store.revoke_session("n" * 32, 2_000_000_000, now=1_900_000_000)
    return rec, open_ask, answered, report, report_body


def assert_full_content(store, rec, open_ask, answered, report, report_body):
    """Content (not counts) equality against the seeded fixture."""
    got = store.get(rec)
    assert got["version"] == 1 and got["dismissed_at"] is not None
    assert got["data"] == record()
    body, meta = store.get_report(rec)
    assert body == report_body and meta["sha256"] == report["sha256"] and meta["size"] == report["size"]
    assert store.get_ask(open_ask["id"])["state"] == "open"
    answered_got = store.get_ask(answered["id"])
    assert answered_got["state"] == "answered" and answered_got["answers"] == {"SEC-1": "plan", "go": True}
    assert len(store.list_usage()) == 2
    assert store.session_revoked("n" * 32) is True


def dump_tables(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr)
                for t in sorted(backup_mod.REQUIRED_TABLES)}
    finally:
        conn.close()


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def run_backup(*argv):
    return subprocess.run(tld_cmd("board", "backup", *argv), capture_output=True, text=True)


@pytest.fixture
def live(tmp_path):
    path = str(tmp_path / "board.sqlite3")
    store = Store(path)
    rec, open_ask, answered, report, report_body = seed(store)
    return path, rec, open_ask, answered, report, report_body


@pytest.fixture
def live_store(tmp_path):
    """The fixture with the Store kept open, so the WAL stays un-checkpointed."""
    path = str(tmp_path / "board.sqlite3")
    store = Store(path)
    seeded = seed(store)
    yield path, store, seeded
    store._db.close()


# ---- backup -------------------------------------------------------------------------

def test_backup_preserves_everything_and_is_private(live, tmp_path):
    path, rec, open_ask, answered, report, report_body = live
    out = str(tmp_path / "pre-migration.sqlite3")
    summary = backup_mod.backup(path, out)
    assert summary == {"schema": SCHEMA_VERSION, "max_schema": SCHEMA_VERSION,
                       "records": 1, "asks": 2, "usage_samples": 2, "reports": 1}
    assert mode(out) == 0o600
    assert_full_content(Store(out), rec, open_ask, answered, report, report_body)


def test_backup_is_consistent_while_the_source_is_open(live_store, tmp_path):
    # The online backup API must see committed writes even with a writer connection still open.
    path, *_ = live_store
    out = str(tmp_path / "live.sqlite3")
    backup_mod.backup(path, out)
    assert Store(out).count() == 1


def test_restore_preserves_uncheckpointed_wal_data(live_store, tmp_path):
    # Regression: a record committed through a live writer connection stays in
    # the WAL. Restore must install a snapshot that includes it, not copy only
    # the main file and report counts observed elsewhere.
    path, store, seeded = live_store
    rec, open_ask, answered, report, report_body = seeded
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("INSERT INTO records(id, version, data) VALUES (?, 1, ?)",
                   ("wal-only--run--x", '{"project":"wal-only"}'))
    writer.commit()  # committed, but deliberately not checkpointed
    assert (tmp_path / "board.sqlite3-wal").stat().st_size > 0
    backup_path = str(tmp_path / "wal-backup.sqlite3")
    backup_mod.backup(path, backup_path)
    target = str(tmp_path / "restored.sqlite3")
    summary = backup_mod.restore(backup_path, target)
    assert summary["records"] == 2
    restored = Store(target)
    assert restored.get("wal-only--run--x") is not None
    assert_full_content(restored, rec, open_ask, answered, report, report_body)
    assert dump_tables(backup_path) == dump_tables(target)
    writer.close()


def test_backup_refuses_to_overwrite_an_existing_file(live, tmp_path):
    path, *_ = live
    out = tmp_path / "taken.sqlite3"
    out.write_bytes(b"keep me")
    with pytest.raises(backup_mod.BackupError, match="refusing to overwrite"):
        backup_mod.backup(path, str(out))
    assert out.read_bytes() == b"keep me"


def test_backup_of_missing_source_is_refused(tmp_path):
    with pytest.raises(backup_mod.BackupError, match="no such database"):
        backup_mod.backup(str(tmp_path / "nope.sqlite3"), str(tmp_path / "out.sqlite3"))


def test_backup_of_a_newer_schema_is_refused(tmp_path):
    path = tmp_path / "newer.sqlite3"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    out = tmp_path / "out.sqlite3"
    with pytest.raises(backup_mod.BackupError, match="newer than schema"):
        backup_mod.backup(str(path), str(out), max_schema=SCHEMA_VERSION)
    assert not out.exists()


def test_failed_backup_leaves_no_partial_file(live, tmp_path):
    path, *_ = live
    out = tmp_path / "out.sqlite3"
    with pytest.raises(backup_mod.BackupError, match="newer than schema"):
        backup_mod.backup(path, str(out), max_schema=1)  # source is newer than allowed
    assert not out.exists()
    assert list(tmp_path.glob(".*.tmp-*")) == []


# ---- verify --------------------------------------------------------------------------

def test_verify_accepts_a_good_backup(live, tmp_path):
    path, *_ = live
    out = str(tmp_path / "good.sqlite3")
    backup_mod.backup(path, out)
    assert backup_mod.inspect(out)["records"] == 1


def test_verify_rejects_corrupt_and_non_sqlite_files(tmp_path):
    garbage = tmp_path / "garbage.sqlite3"
    garbage.write_bytes(b"this is not a sqlite database at all")
    with pytest.raises(backup_mod.BackupError, match="not a readable SQLite database"):
        backup_mod.inspect(str(garbage))
    torn = tmp_path / "torn.sqlite3"
    torn.write_bytes(b"SQLite format 3\x00" + b"\x00" * 64)
    with pytest.raises(backup_mod.BackupError):
        backup_mod.inspect(str(torn))


def test_verify_rejects_a_database_missing_board_tables(tmp_path):
    path = tmp_path / "bare.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE records(id TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL)")
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()
    with pytest.raises(backup_mod.BackupError, match="missing tables"):
        backup_mod.inspect(str(path))


def test_verify_rejects_a_newer_schema(tmp_path):
    path = tmp_path / "v99.sqlite3"
    db = sqlite3.connect(path)
    _create_board_shape(db)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    with pytest.raises(backup_mod.BackupError, match="newer than schema"):
        backup_mod.inspect(str(path))
    # The ceiling cannot be raised above what this code supports: a larger
    # --max-schema does not authorize a schema this image cannot open.
    with pytest.raises(backup_mod.BackupError, match="newer than schema"):
        backup_mod.inspect(str(path), max_schema=99)


def _create_board_shape(db, version=SCHEMA_VERSION):
    for table, columns in [
        ("records", "id TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL"),
        ("asks", "id TEXT PRIMARY KEY, state TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL"),
        ("revoked_sessions", "nonce TEXT PRIMARY KEY, expires INTEGER NOT NULL"),
        ("dismissals", "doc_id TEXT PRIMARY KEY, version INTEGER NOT NULL, dismissed_at TEXT NOT NULL"),
        ("usage_samples", "kind TEXT NOT NULL, resets_at INTEGER NOT NULL, observed_at INTEGER NOT NULL, "
                          "utilization REAL NOT NULL, plan TEXT NOT NULL, factor REAL NOT NULL, "
                          "source TEXT NOT NULL, PRIMARY KEY (kind, resets_at, observed_at)"),
        ("reports", "doc_id TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, "
                    "created_at TEXT NOT NULL, body BLOB NOT NULL"),
    ]:
        db.execute(f"CREATE TABLE {table}({columns})")
    db.execute("CREATE INDEX asks_state ON asks(state, created_at)")
    db.execute(f"PRAGMA user_version = {version}")


def test_verify_rejects_wrong_column_shape(tmp_path):
    # integrity_check passes and the table names are right, but the columns
    # are not the board's: this must be refused, not restored.
    path = tmp_path / "wrong-shape.sqlite3"
    db = sqlite3.connect(path)
    _create_board_shape(db)
    db.execute("ALTER TABLE records RENAME TO records_ok")
    db.execute("CREATE TABLE records(id TEXT PRIMARY KEY, version TEXT, payload TEXT)")
    db.commit()
    db.close()
    with pytest.raises(backup_mod.BackupError, match="wrong shape"):
        backup_mod.inspect(str(path))


def test_verify_rejects_extra_table_and_wrong_primary_key(tmp_path):
    path = tmp_path / "extra.sqlite3"
    db = sqlite3.connect(path)
    _create_board_shape(db)
    db.execute("CREATE TABLE surprise(id TEXT)")
    db.commit()
    db.close()
    with pytest.raises(backup_mod.BackupError, match="unexpected tables"):
        backup_mod.inspect(str(path))
    path2 = tmp_path / "no-pk.sqlite3"
    db = sqlite3.connect(path2)
    _create_board_shape(db)
    db.execute("ALTER TABLE records RENAME TO records_ok")
    db.execute("CREATE TABLE records(id TEXT, version INTEGER NOT NULL, data TEXT NOT NULL)")
    db.commit()
    db.close()
    with pytest.raises(backup_mod.BackupError, match="wrong shape"):
        backup_mod.inspect(str(path2))


def test_verify_accepts_current_shape_with_older_user_version(tmp_path):
    # A current-shape database carrying an older user_version number is
    # accepted: shape, not the number, is what this code can open. A
    # genuinely older layout (missing tables) is refused instead — see
    # test_verify_rejects_a_genuinely_older_layout below. (This fixture
    # has the current shape; it does not claim historical migration
    # support for schema-3 layouts.)
    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    _create_board_shape(db, version=3)
    db.execute("INSERT INTO records(id, version, data) VALUES ('old--run--x', 1, '{}')")
    db.commit()
    db.close()
    assert backup_mod.inspect(str(path))["schema"] == 3


def test_verify_rejects_a_genuinely_older_layout(tmp_path):
    # A real older database (only the tables that existed then) is refused
    # with the documented upgrade path, rather than silently accepted.
    path = tmp_path / "v3.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE records(id TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL)")
    db.execute("CREATE TABLE asks(id TEXT PRIMARY KEY, state TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL)")
    db.execute("CREATE TABLE revoked_sessions(nonce TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
    db.execute("INSERT INTO records VALUES ('old--run--x', 1, '{}')")
    db.execute("PRAGMA user_version = 3")
    db.commit()
    db.close()
    with pytest.raises(backup_mod.BackupError, match="missing tables"):
        backup_mod.inspect(str(path))
    # The safe upgrade path: open it with the current Store (which adds
    # the missing tables in place), then the backup tool accepts it.
    upgraded = Store(str(path))
    assert upgraded.schema_version() == SCHEMA_VERSION
    upgraded._db.close()
    assert backup_mod.inspect(str(path))["schema"] == SCHEMA_VERSION


def test_verify_missing_file(tmp_path):
    with pytest.raises(backup_mod.BackupError, match="no such file"):
        backup_mod.inspect(str(tmp_path / "absent.sqlite3"))


def test_inspect_does_not_create_a_missing_file(tmp_path):
    missing = tmp_path / "absent.sqlite3"
    with pytest.raises(backup_mod.BackupError):
        backup_mod.inspect(str(missing))
    assert not missing.exists()


# ---- restore --------------------------------------------------------------------------

def test_restore_installs_a_verified_backup(live, tmp_path):
    path, rec, open_ask, answered, report, report_body = live
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(path, backup_path)
    target = str(tmp_path / "new-home" / "board.sqlite3")
    os.mkdir(tmp_path / "new-home")
    summary = backup_mod.restore(backup_path, target)
    assert summary["records"] == 1 and summary["asks"] == 2
    assert mode(target) == 0o600
    assert_full_content(Store(target), rec, open_ask, answered, report, report_body)
    assert dump_tables(backup_path) == dump_tables(target)


def test_restore_refuses_to_overwrite_without_force(live, tmp_path):
    path, *_ = live
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(path, backup_path)
    target = tmp_path / "occupied.sqlite3"
    target.write_bytes(b"the current database")
    with pytest.raises(backup_mod.BackupError, match="refusing to overwrite"):
        backup_mod.restore(backup_path, str(target))
    assert target.read_bytes() == b"the current database"
    backup_mod.restore(backup_path, str(target), force=True)
    assert Store(str(target)).count() == 1


def test_restore_refuses_sidecars_even_with_force(live, tmp_path):
    # Sidecars mean un-checkpointed state: force must not move or delete
    # them. The target and the sidecar are left byte-for-byte unchanged.
    path, *_ = live
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(path, backup_path)
    target = tmp_path / "board.sqlite3"
    target.write_bytes(b"old")
    (tmp_path / "board.sqlite3-wal").write_bytes(b"stale wal")
    with pytest.raises(backup_mod.BackupError, match="sidecar"):
        backup_mod.restore(backup_path, str(target), force=True)
    assert target.read_bytes() == b"old"
    assert (tmp_path / "board.sqlite3-wal").read_bytes() == b"stale wal"
    assert not list(tmp_path.glob(".board.sqlite3.previous-*"))


def test_restore_refuses_sidecars_without_force(live, tmp_path):
    path, *_ = live
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(path, backup_path)
    (tmp_path / "board.sqlite3-wal").write_bytes(b"live wal")
    with pytest.raises(backup_mod.BackupError, match="sidecar"):
        backup_mod.restore(backup_path, str(tmp_path / "board.sqlite3"))
    assert (tmp_path / "board.sqlite3-wal").read_bytes() == b"live wal"


def test_restore_refuses_alias_and_symlink(live, tmp_path):
    path, *_ = live
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(path, backup_path)
    with pytest.raises(backup_mod.BackupError, match="same file"):
        backup_mod.restore(backup_path, backup_path, force=True)
    link = tmp_path / "link.sqlite3"
    link.symlink_to(backup_path)
    with pytest.raises(backup_mod.BackupError):
        backup_mod.restore(str(link), str(tmp_path / "target.sqlite3"))
    with pytest.raises(backup_mod.BackupError, match="symlink"):
        backup_mod.restore(backup_path, str(link), force=True)


def test_backup_refuses_symlink_source(live, tmp_path):
    path, *_ = live
    link = tmp_path / "link.sqlite3"
    link.symlink_to(path)
    with pytest.raises(backup_mod.BackupError):
        backup_mod.backup(str(link), str(tmp_path / "out.sqlite3"))


def test_inspect_refuses_a_file_with_sidecars(live, tmp_path):
    # A live WAL database is not a standalone snapshot; verify must not read
    # through its sidecars and report success for a file that will not stand alone.
    path, *_ = live
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("INSERT INTO records(id, version, data) VALUES ('sidecar--run--x', 1, '{}')")
    conn.commit()
    with pytest.raises(backup_mod.BackupError, match="sidecar"):
        backup_mod.inspect(path)
    conn.close()


def test_restore_refuses_a_corrupt_backup_and_leaves_the_target_alone(live, tmp_path):
    path, *_ = live
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"garbage")
    target = tmp_path / "board.sqlite3"
    target.write_bytes(b"current")
    with pytest.raises(backup_mod.BackupError):
        backup_mod.restore(str(corrupt), str(target), force=True)
    assert target.read_bytes() == b"current"


# ---- CLI ------------------------------------------------------------------------------

def test_cli_backup_verify_restore_round_trip(live, tmp_path):
    path, rec, open_ask, answered, report, report_body = live
    out = str(tmp_path / "cli-backup.sqlite3")
    r = run_backup("backup", path, "--out", out)
    assert r.returncode == 0, r.stderr
    assert "schema" in r.stdout and f"sha256 {out}: {hashlib.sha256(open(out, 'rb').read()).hexdigest()}" in r.stdout
    assert run_backup("verify", out).returncode == 0
    target = str(tmp_path / "cli-restored.sqlite3")
    r = run_backup("restore", out, "--db", target)
    assert r.returncode == 0, r.stderr
    assert Store(target).get(rec)["id"] == rec


def test_cli_refusals_exit_1_with_a_prefixed_line(live, tmp_path):
    path, *_ = live
    out = str(tmp_path / "once.sqlite3")
    assert run_backup("backup", path, "--out", out).returncode == 0
    r = run_backup("backup", path, "--out", out)
    assert r.returncode == 1 and r.stderr.startswith("board_backup: ")
    occupied = tmp_path / "occupied.sqlite3"
    occupied.write_bytes(b"the current database")
    r = run_backup("restore", out, "--db", str(occupied))
    assert r.returncode == 1 and "refusing to overwrite" in r.stderr
    assert occupied.read_bytes() == b"the current database"
    r = run_backup("verify", str(tmp_path / "missing.sqlite3"))
    assert r.returncode == 1 and r.stderr.startswith("board_backup: ")


def test_cli_bad_schema_ceiling_exits_2(live, tmp_path):
    path, *_ = live
    r = run_backup("backup", path, "--out", str(tmp_path / "x.sqlite3"), "--max-schema", "0")
    assert r.returncode == 2 and "--max-schema" in r.stderr


def test_cli_unknown_subcommand_exits_2():
    assert run_backup("frobnicate").returncode == 2


def test_cli_max_schema_above_supported_exits_2(live, tmp_path):
    path, *_ = live
    r = run_backup("backup", path, "--out", str(tmp_path / "x.sqlite3"), "--max-schema", "99")
    assert r.returncode == 2 and "--max-schema" in r.stderr
    assert not (tmp_path / "x.sqlite3").exists()


# ---- R2: atomic no-clobber, schema ceiling, offline-only force ----------------

def test_future_schema_refused_even_with_a_larger_max_schema(tmp_path):
    for operation in ("backup", "restore", "inspect"):
        src = tmp_path / f"future-{operation}.sqlite3"
        db = sqlite3.connect(src)
        _create_board_shape(db)
        db.execute("PRAGMA user_version = 99")
        db.commit()
        db.close()
        dest = tmp_path / f"dest-{operation}.sqlite3"
        with pytest.raises(backup_mod.BackupError, match="newer than schema"):
            if operation == "inspect":
                backup_mod.inspect(str(src), max_schema=99)
            else:
                getattr(backup_mod, operation)(str(src), str(dest), max_schema=99)
        assert not dest.exists()


def _inject_destination_creator(dest: Path, monkeypatch, sentinel=b"concurrent creator"):
    injected = []

    def hook(original):
        def wrapped(a, b, *args, **kwargs):
            if Path(b) == dest and not injected:
                dest.write_bytes(sentinel)
                injected.append(True)
            return original(a, b, *args, **kwargs)

        return wrapped

    for name in ("link", "replace", "rename"):
        monkeypatch.setattr(os, name, hook(getattr(os, name)))
    return injected


def test_backup_does_not_clobber_a_destination_created_at_publication(live, tmp_path, monkeypatch):
    path, *_ = live
    dest = tmp_path / "race.sqlite3"
    injected = _inject_destination_creator(dest, monkeypatch)
    with pytest.raises(backup_mod.BackupError):
        backup_mod.backup(path, str(dest))
    assert injected
    assert dest.read_bytes() == b"concurrent creator"
    assert list(tmp_path.glob(".*.tmp-*")) == []


def test_restore_does_not_clobber_a_destination_created_at_publication(live, tmp_path, monkeypatch):
    path, *_ = live
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(path, backup_path)
    dest = tmp_path / "race-target.sqlite3"
    injected = _inject_destination_creator(dest, monkeypatch)
    with pytest.raises(backup_mod.BackupError):
        backup_mod.restore(backup_path, str(dest))
    assert injected
    assert dest.read_bytes() == b"concurrent creator"


def test_repeated_forced_restores_keep_every_prior_state(tmp_path):
    # No `live` fixture: this test owns every path so no Store is left
    # open holding a WAL on a shared name.
    rec = "f-running-ok--run--plan-f-running-ok"
    waiting = "f-waiting--run--plan-f-waiting"
    first_store = Store(str(tmp_path / "seed-first.sqlite3"))
    first_store.set(rec, record(), None)
    first_store._db.close()
    first = str(tmp_path / "first.sqlite3")
    backup_mod.backup(str(tmp_path / "seed-first.sqlite3"), first)
    second_store = Store(str(tmp_path / "seed-second.sqlite3"))
    second_store.set(waiting, record(waiting), None)
    second_store._db.close()
    second = str(tmp_path / "second.sqlite3")
    backup_mod.backup(str(tmp_path / "seed-second.sqlite3"), second)
    target = tmp_path / "board.sqlite3"
    pre_store = Store(str(target))
    pre_store.set(rec, record(), None)
    pre_store._db.close()
    backup_mod.restore(first, str(target), force=True)
    backup_mod.restore(second, str(target), force=True)
    priors = sorted(tmp_path.glob(".board.sqlite3.previous-*"))
    assert len(priors) == 2 and all(p.is_dir() for p in priors)
    assert all(mode(p) == 0o700 for p in priors)
    contents = sorted(p.read_bytes() for prior in priors for p in prior.iterdir())
    assert all(mode(p) == 0o600 for prior in priors for p in prior.iterdir())
    # Both priors are readable databases, one holding the pre-restore
    # record and one holding the first restore's record.
    seen = []
    for prior in priors:
        for p in prior.iterdir():
            conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            try:
                seen.append(sorted(r[0] for r in conn.execute("SELECT id FROM records")))
            finally:
                conn.close()
    # One prior is the pre-restore state (rec), the other is the first
    # restore's state (the seeded live database, which also holds rec) —
    # distinct snapshots, both preserved and readable.
    assert seen == [[rec], [rec]]
    assert len(set(contents)) == 2
    assert Store(str(target)).get(waiting)["id"] == waiting


def test_force_refuses_an_active_wal_writer(tmp_path):
    rec = "f-running-ok--run--plan-f-running-ok"
    seed_store = Store(str(tmp_path / "seed.sqlite3"))
    seed_store.set(rec, record(), None)
    seed_store._db.close()
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(str(tmp_path / "seed.sqlite3"), backup_path)
    target = str(tmp_path / "board.sqlite3")
    target_store = Store(target)
    target_store.set(rec, record(), None)
    target_store._db.close()
    writer = sqlite3.connect(target)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO records(id, version, data) VALUES ('uncommitted', 1, '{}')")
        with pytest.raises(backup_mod.BackupError, match="sidecar"):
            backup_mod.restore(backup_path, target, force=True)
        writer.rollback()
    finally:
        writer.close()
    assert Store(target).get(rec)["id"] == rec


@pytest.mark.parametrize("failure", ["publication", "collision", "recovery"])
def test_force_publication_failure_keeps_target_and_prior_snapshot(tmp_path, monkeypatch, failure):
    seed_store = Store(str(tmp_path / "seed.sqlite3"))
    seed_store.set("f-running-ok--run--plan-f-running-ok",
                   record("f-running-ok--run--plan-f-running-ok"), None)
    seed_store._db.close()
    backup_path = str(tmp_path / "backup.sqlite3")
    backup_mod.backup(str(tmp_path / "seed.sqlite3"), backup_path)
    target = tmp_path / "board.sqlite3"
    target.write_bytes(b"current-state")
    real_link = os.link
    calls = []

    def failing_link(a, b, *args, **kwargs):
        calls.append((a, b))
        if len(calls) == 1:
            if failure == "collision":
                with target.open("xb") as handle:
                    handle.write(b"concurrent creator")
                return real_link(a, b, *args, **kwargs)
            raise OSError("injected publication failure")
        if failure == "recovery":
            raise OSError("injected recovery failure")
        return real_link(a, b, *args, **kwargs)

    monkeypatch.setattr(os, "link", failing_link)
    with pytest.raises(backup_mod.BackupError, match="preserved") as error:
        backup_mod.restore(backup_path, str(target), force=True)
    priors = list(tmp_path.glob(".board.sqlite3.previous-*"))
    assert len(priors) == 1 and (priors[0] / "board.sqlite3").read_bytes() == b"current-state"
    asides = list(tmp_path.glob(".*.aside-*"))
    if failure == "publication":
        assert target.read_bytes() == b"current-state"
        assert not asides
    else:
        assert len(asides) == 1 and asides[0].read_bytes() == b"current-state"
        assert str(asides[0]) in str(error.value)
        if failure == "collision":
            assert target.read_bytes() == b"concurrent creator"
        else:
            assert not target.exists()
    assert len(calls) == 2


def test_backup_of_missing_source_does_not_create_it(tmp_path):
    missing = tmp_path / "absent.sqlite3"
    with pytest.raises(backup_mod.BackupError, match="no such database"):
        backup_mod.backup(str(missing), str(tmp_path / "out.sqlite3"))
    assert not missing.exists()
    assert not (tmp_path / "out.sqlite3").exists()
