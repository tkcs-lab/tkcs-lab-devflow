#!/usr/bin/env python3
"""Consistent backup, verification and restore of the board's SQLite database.

    tld board backup backup DB --out BACKUP [--max-schema N]
    tld board backup verify BACKUP [--max-schema N]
    tld board backup restore BACKUP --db DB [--force] [--max-schema N]

`backup` copies a live database with SQLite's online backup API (never a plain
file copy, which can capture a torn WAL state), then verifies the copy it
actually made. `verify` checks a file that is already a single standalone
SQLite database: it must be readable, pass `PRAGMA integrity_check`, hold every
board table with the exact columns and primary keys this code needs, and not
be newer than the schema this code supports. `restore` re-verifies the backup,
snapshots it again with the online backup API into a private temporary file
in the target directory, re-verifies *that* snapshot, and only then installs
it. The installed file is therefore the exact artifact that was verified, not
a separately observed source: a backup that carries un-checkpointed WAL data
next to it is never installed by copying only the main file.

No-overwrite is atomic, not check-then-replace. Every publication uses
`os.link` from a private temporary file in the destination directory (same
filesystem) into the destination name: `os.link` fails with EEXIST when a
destination appeared at the last moment, so an unrelated file created by a
concurrent creator survives untouched and the operation fails. There is no
`os.replace`/`os.rename` publication anywhere in this module. Temporary
files and prior snapshots are created exclusively with mode 0600/0700
before any byte is written and are removed on failure. This no-clobber
guarantee holds inside a trusted directory: it protects against races, not
against a hostile local user able to write the destination directory.

Schema ceiling: a database whose `user_version` is above `SCHEMA_VERSION`
(the newest schema this code can open) is refused by `inspect`, `backup` and
`restore` no matter what `--max-schema` says — the flag can only lower the
ceiling, never raise it above what this code supports. A database whose
tables do not match the current shape (a genuinely older layout, missing or
differently shaped tables) is likewise refused. This module does no
migration: the safe source-upgrade path is to open the source with the
current image's `tld.board.store.Store` (or the server), whose idempotent
`_migrate` adds missing tables in place, and only then back it up.

Restore is offline only: stop the board first, so no writer has the target
open. A target with `-wal`/`-shm`/`-journal` sidecars is refused even with
`--force` — sidecars mean un-checkpointed state, and moving or deleting
them could lose committed rows; stop the server, let it checkpoint, and
only then restore, never delete a sidecar by hand. With `--force` and no
sidecars, the prior database is first copied to a unique, private
`.previous-<random>` directory in the target's directory (never a
PID-based name, so repeated invocations and PID reuse cannot overwrite an
earlier recovery state), and the target is left untouched until that copy
is verified byte-for-byte. If publication then fails, the prior snapshot stays
where it was put and the error names it. `--force` gives no protection
against an active writer that has not left sidecars; the offline contract
above is the whole guarantee.

A backup or target that is a symlink, or the same file as the other side,
is refused. Sources are opened read-only (`mode=ro`) wherever a check or
the backup API source is what is needed, so a check never creates or
mutates a database file and a missing source is never silently created.

The `.secret` cookie-signing file is not part of a backup: without it the
owner simply logs in again. Exit 0 on success, 1 with a `board_backup: `
line on stderr for a refused backup or restore, 2 for a bad command line.
Python 3.11+, stdlib only.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sqlite3
import sys
from pathlib import Path

from tld.board.store import SCHEMA_VERSION

REQUIRED_TABLES = {"records", "asks", "revoked_sessions", "dismissals", "usage_samples", "reports"}

# table -> tuple of (name, declared type, notnull, pk position) as reported by
# PRAGMA table_info, in column order. This is the shape Store._migrate creates;
# a database whose tables differ in any of these is not a board database this
# code can open, even if it passes integrity_check.
EXPECTED_COLUMNS = {
    "records": (("id", "TEXT", 0, 1), ("version", "INTEGER", 1, 0), ("data", "TEXT", 1, 0)),
    "asks": (("id", "TEXT", 0, 1), ("state", "TEXT", 1, 0), ("created_at", "TEXT", 1, 0),
             ("data", "TEXT", 1, 0)),
    "revoked_sessions": (("nonce", "TEXT", 0, 1), ("expires", "INTEGER", 1, 0)),
    "dismissals": (("doc_id", "TEXT", 0, 1), ("version", "INTEGER", 1, 0),
                   ("dismissed_at", "TEXT", 1, 0)),
    "usage_samples": (("kind", "TEXT", 1, 1), ("resets_at", "INTEGER", 1, 2),
                      ("observed_at", "INTEGER", 1, 3), ("utilization", "REAL", 1, 0),
                      ("plan", "TEXT", 1, 0), ("factor", "REAL", 1, 0), ("source", "TEXT", 1, 0)),
    "reports": (("doc_id", "TEXT", 0, 1), ("size", "INTEGER", 1, 0), ("sha256", "TEXT", 1, 0),
                ("created_at", "TEXT", 1, 0), ("body", "BLOB", 1, 0)),
}

_COUNTED = ("records", "asks", "usage_samples", "reports")

_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


class BackupError(Exception):
    """The backup, verification or restore was refused; the message is the operator's reason."""


def _readonly_uri(path: str) -> str:
    return Path(path).resolve().as_uri() + "?mode=ro"


def _connect_readonly(path: str) -> sqlite3.Connection:
    """Open `path` read-only so a check never creates or mutates a database file."""
    try:
        return sqlite3.connect(_readonly_uri(path), uri=True, timeout=10)
    except sqlite3.Error as exc:
        raise BackupError(f"cannot open {path}: {exc}") from exc


def _schema_version(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error as exc:
        raise BackupError(f"cannot read the schema version: {exc}") from exc


def _check_version(version: int, max_schema: int) -> None:
    """Enforce the supported schema ceiling. `--max-schema` may only lower it."""
    if version > SCHEMA_VERSION:
        raise BackupError(
            f"schema {version} is newer than schema {SCHEMA_VERSION}: the newest schema "
            f"this code supports (--max-schema cannot raise that ceiling)")
    if version > max_schema:
        raise BackupError(
            f"schema {version} is newer than schema {max_schema}: this image cannot open it")


def _check_schema_shape(conn: sqlite3.Connection) -> None:
    """Reject tables whose columns, types, nullability or primary keys differ
    from the shape Store creates. Missing tables are reported by name."""
    for table in sorted(EXPECTED_COLUMNS):
        try:
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        except sqlite3.Error as exc:
            raise BackupError(f"cannot inspect table {table}: {exc}") from exc
        if not rows:
            raise BackupError(
                f"missing tables: {table} (genuinely older layout: upgrade the source "
                "by opening it with the current image's Store/server first, then back it up)")
        actual = tuple((row[1], str(row[2]).upper(), row[3], row[5]) for row in rows)
        if actual != EXPECTED_COLUMNS[table]:
            raise BackupError(
                f"table {table} has the wrong shape: expected {EXPECTED_COLUMNS[table]}, got {actual}")
    try:
        present = {row[0] for row in
                   conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                "AND name NOT LIKE 'sqlite_%'").fetchall()}
    except sqlite3.Error as exc:
        raise BackupError(f"cannot list the tables: {exc}") from exc
    extra = sorted(present - set(EXPECTED_COLUMNS))
    if extra:
        raise BackupError(f"unexpected tables: {', '.join(extra)}")


def inspect(path: str, max_schema: int = SCHEMA_VERSION) -> dict:
    """Verify a standalone database file and return its summary.

    The file must be a single SQLite database with no `-wal`/`-shm`/`-journal`
    sidecars (a backup made by `backup` is one, because the online backup API
    writes the whole database into the destination). A file with sidecars is
    refused rather than read through them: callers must snapshot it first with
    the online backup API. Raise BackupError when refused.
    """
    if os.path.islink(path):
        raise BackupError(f"refusing to inspect a symlink: {path}")
    if not os.path.isfile(path):
        raise BackupError(f"no such file: {path}")
    for suffix in _SIDECAR_SUFFIXES:
        if os.path.lexists(str(path) + suffix):
            raise BackupError(
                f"{path} has a {suffix} sidecar: it is not a standalone snapshot; "
                "back it up with the online backup API first")
    conn = _connect_readonly(path)
    try:
        try:
            # SELECT 1 can succeed without reading the database header.
            page_count = conn.execute("PRAGMA page_count").fetchone()
        except sqlite3.Error as exc:
            raise BackupError(f"not a readable SQLite database: {exc}") from exc
        if page_count is None:
            raise BackupError("not a readable SQLite database")
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.Error as exc:
            raise BackupError(f"integrity check failed: {exc}") from exc
        if [row[0] for row in rows] != ["ok"]:
            raise BackupError(f"integrity check failed: {rows[0][0] if rows else 'no result'}")
        version = _schema_version(conn)
        _check_version(version, max_schema)
        _check_schema_shape(conn)
        counts = {}
        for table in _COUNTED:
            try:
                counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error as exc:
                raise BackupError(f"cannot count {table}: {exc}") from exc
    finally:
        conn.close()
    return {"schema": version, "max_schema": max_schema, **counts}


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _check_not_aliased(src: str, dest: Path) -> None:
    if os.path.islink(str(dest)) or os.path.islink(src):
        raise BackupError(f"refusing to use a symlink as a backup or database path: {dest}")
    if os.path.exists(str(dest)) and _same_file(src, str(dest)):
        raise BackupError(f"source and destination are the same file: {src} and {dest}")


def _create_private_tmp(parent: Path, prefix: str) -> Path:
    """Create a uniquely named file in `parent` with mode 0600 before writing.

    O_EXCL means a concurrent creator of the same name is never clobbered;
    the loop retries with a fresh name instead of unlinking a predictable
    path. The caller owns the returned file and must remove it on failure.
    """
    for attempt in range(100):
        candidate = parent / f".{prefix}-{os.getpid()}-{attempt}"
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate
    raise BackupError(f"could not allocate a private temporary file in {parent}")


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _publish_no_clobber(tmp: Path, dest: Path) -> None:
    """Publish `tmp` as `dest` without ever overwriting an existing file.

    `os.link` on the same filesystem is atomic and fails with EEXIST when
    `dest` appeared at the last moment, so a concurrent creator's file
    survives untouched. The temporary name is then unlinked; the
    destination is a hard link to the verified file, mode already 0600.
    """
    try:
        os.link(tmp, dest)
    except FileExistsError:
        raise BackupError(f"refusing to overwrite existing file: {dest}") from None
    except OSError as exc:
        raise BackupError(f"cannot publish {dest}: {exc}") from exc
    try:
        os.unlink(tmp)
    except OSError as exc:
        raise BackupError(
            f"published {dest} but could not remove the temporary file {tmp}: {exc}") from exc


def _publish_force(tmp: Path, target: Path, prior_dir: Path) -> None:
    """Replace an existing target (prior state already preserved at
    `prior_dir`) with the verified `tmp`, without ever clobbering an
    unrelated file that appeared in between.

    The current target is renamed aside to a unique, private name first
    (a rename, not a deletion: the preserved copy in `prior_dir` is the
    recovery state), then `tmp` is published with `os.link`. If the link
    fails, attempt no-clobber recovery from the renamed-aside file. If
    another creator occupies the target, leave that file untouched and
    retain the original at its aside path as well as in the verified prior
    snapshot. Report the recovery paths rather than overwriting either file.
    """
    aside = target.parent / f".{target.name}.aside-{secrets.token_hex(16)}"
    try:
        os.rename(target, aside)
    except OSError as exc:
        raise BackupError(
            f"could not move the current database aside at {target}: {exc}; "
            f"the prior database is preserved at {prior_dir}") from exc
    try:
        _publish_no_clobber(tmp, target)
    except BackupError as exc:
        try:
            _publish_no_clobber(aside, target)
        except BackupError as recovery:
            raise BackupError(
                f"{exc}; automatic recovery refused: {recovery}; "
                f"the original database is retained at {aside} and the prior "
                f"database is preserved at {prior_dir}") from exc
        raise BackupError(
            f"{exc}; the target was restored unchanged and the prior database "
            f"is preserved at {prior_dir}") from exc
    except BaseException as exc:
        try:
            _publish_no_clobber(aside, target)
        except BackupError as recovery:
            exc.add_note(f"Automatic recovery refused: {recovery}; original "
                         f"database at {aside}, prior snapshot at {prior_dir}")
        raise
    _remove_quietly(aside)


def _snapshot(src: str, tmp: Path) -> None:
    """Copy `src` into the pre-created private file `tmp` with the online
    backup API. The source is opened read-only (`mode=ro`), so snapshotting
    never creates or mutates the source. Both connections are closed
    explicitly; a failure leaves `tmp` for the caller to remove."""
    source_conn = None
    dest_conn = None
    try:
        source_conn = _connect_readonly(src)
        dest_conn = sqlite3.connect(str(tmp), timeout=30)
        source_conn.backup(dest_conn)
        # The backup API inherits the source journal mode (WAL for the board),
        # which would leave the destination with -wal/-shm sidecars and not
        # standalone. Convert it to DELETE mode so the file is self-contained.
        dest_conn.execute("PRAGMA journal_mode=DELETE")
    except sqlite3.Error as exc:
        raise BackupError(f"backup failed: {exc}") from exc
    finally:
        if dest_conn is not None:
            dest_conn.close()
        if source_conn is not None:
            source_conn.close()


def backup(src: str, out: str, max_schema: int = SCHEMA_VERSION) -> dict:
    """Copy `src` to `out` transactionally and verify the copy. Returns inspect(out).

    Refuses to overwrite an existing `out`, to back up a source that is newer
    than `max_schema` or newer than this code supports, and to back up a
    symlink or a destination that aliases the source. The copy is written to
    a private temporary sibling and published with `os.link` (no-clobber)
    only after verification, so a failed backup never leaves a usable-looking
    file at `out` and a concurrent creator of `out` is never clobbered.
    `out` ends up mode 0600. The source may be live: the online backup API
    reads a consistent snapshot even with a writer connection open.
    """
    if not os.path.isfile(src) or os.path.islink(src):
        raise BackupError(f"no such database: {src}")
    dest = Path(out)
    if dest.parent != Path(".") and not dest.parent.is_dir():
        raise BackupError(f"no such directory: {dest.parent}")
    if os.path.lexists(dest):
        raise BackupError(f"refusing to overwrite existing backup: {out}")
    _check_not_aliased(src, dest)
    probe = _connect_readonly(src)
    try:
        _check_version(_schema_version(probe), max_schema)
    finally:
        probe.close()
    tmp = _create_private_tmp(dest.parent, f"{dest.name}.tmp")
    try:
        _snapshot(src, tmp)
        os.chmod(tmp, 0o600)
        summary = inspect(str(tmp), max_schema=max_schema)
        _publish_no_clobber(tmp, dest)
    except BackupError:
        _remove_quietly(tmp)
        raise
    except OSError as exc:
        _remove_quietly(tmp)
        raise BackupError(f"backup failed: {exc}") from exc
    return summary


def _sidecars(target: Path) -> list[str]:
    return [str(target) + suffix for suffix in _SIDECAR_SUFFIXES
            if os.path.lexists(str(target) + suffix)]


def _copy_private(src: str, dest: Path) -> None:
    """Copy `src` to a new `dest` with mode 0600, without following symlinks."""
    src_fd = os.open(src, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        dest_fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except BaseException:
        os.close(src_fd)
        raise
    try:
        while True:
            chunk = os.read(src_fd, 1024 * 1024)
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                view = view[os.write(dest_fd, view):]
        os.fsync(dest_fd)
    finally:
        os.close(dest_fd)
        os.close(src_fd)


def _reserve_prior_snapshot(target: Path) -> Path:
    """Copy the current `target` into a unique, private directory beside it.

    The name carries 128 bits of randomness, never a PID, so repeated
    forced restores (including after PID reuse) each keep their own
    recovery state. The directory is mode 0700 and the copy mode 0600.
    On any failure the partial directory is removed and the target is
    left untouched.
    """
    for _ in range(100):
        prior_dir = target.parent / f".{target.name}.previous-{secrets.token_hex(16)}"
        try:
            os.mkdir(prior_dir, 0o700)
        except FileExistsError:
            continue
        break
    else:
        raise BackupError(f"could not allocate a private prior-snapshot directory in {target.parent}")
    try:
        os.chmod(prior_dir, 0o700)
        expected = sha256(str(target))
        _copy_private(str(target), prior_dir / target.name)
        # Verify the recovery copy byte-for-byte before touching the live
        # target: a prior state that does not read back identically is not
        # a recovery state.
        if sha256(str(prior_dir / target.name)) != expected:
            raise BackupError("the preserved prior database does not match the original")
    except BaseException:
        try:
            (prior_dir / target.name).unlink()
        except OSError:
            pass
        try:
            prior_dir.rmdir()
        except OSError:
            pass
        raise
    return prior_dir


def restore(src: str, db: str, force: bool = False, max_schema: int = SCHEMA_VERSION) -> dict:
    """Install a verified backup at `db`; raise BackupError when refused.

    Offline procedure: stop the board first. Refuses to overwrite an
    existing `db` without `force`, refuses a target with `-wal`/`-shm`/
    `-journal` sidecars even with `--force`, and refuses a source or
    target that is a symlink or aliases the other. The backup is verified,
    then re-snapshotted with the online backup API into a private
    temporary file in `db`'s directory and verified again; only that
    snapshot is published, with `os.link` (no-clobber), mode 0600. With
    `--force` and an existing target, the prior database is first copied
    to a unique, private `.previous-<random>` sibling directory and
    verified byte-for-byte; the target is not touched before that copy exists.
    If publication fails, the prior snapshot stays in place and the error
    names it. The returned summary describes the installed snapshot.
    """
    if not os.path.isfile(src) or os.path.islink(src):
        raise BackupError(f"no such backup: {src}")
    target = Path(db)
    if target.is_symlink():
        raise BackupError(f"refusing to replace a symlink as the database: {db}")
    if target.parent != Path(".") and not target.parent.is_dir():
        raise BackupError(f"no such directory: {target.parent}")
    _check_not_aliased(src, target)
    sidecars = _sidecars(target)
    if sidecars:
        raise BackupError(
            f"{db} has sidecar(s) {', '.join(sidecars)}: the board is still running or has "
            "not checkpointed. Stop the board first and let it checkpoint (do not delete "
            "the sidecars); restore is offline only, even with --force")
    if target.exists() and not force:
        raise BackupError(
            f"refusing to overwrite existing database: {db} (use --force to replace it; "
            "the prior database is kept aside, not deleted)")
    inspect(src, max_schema=max_schema)
    tmp = _create_private_tmp(target.parent, f"{target.name}.restore")
    prior_dir: Path | None = None
    try:
        _snapshot(src, tmp)
        os.chmod(tmp, 0o600)
        summary = inspect(str(tmp), max_schema=max_schema)
        if force and target.exists():
            try:
                prior_dir = _reserve_prior_snapshot(target)
            except OSError as exc:
                raise BackupError(
                    f"could not preserve the prior database at {db}: {exc}; "
                    "the target was left untouched") from exc
        if prior_dir is not None:
            _publish_force(tmp, target, prior_dir)
        else:
            try:
                _publish_no_clobber(tmp, target)
            except BackupError as exc:
                raise BackupError(f"{exc}; the target was left as it was") from exc
        return summary
    except BackupError:
        _remove_quietly(tmp)
        raise
    except OSError as exc:
        _remove_quietly(tmp)
        raise BackupError(f"restore failed: {exc}") from exc


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _summary_line(action: str, path: str, summary: dict) -> str:
    return (f"{action} {path}: schema {summary['schema']} (max {summary['max_schema']}), "
            f"{summary['records']} records, {summary['asks']} asks, "
            f"{summary['usage_samples']} usage samples, {summary['reports']} reports")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tld board backup",
                                     description="Consistent backup, verification and restore of the board database.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_backup = sub.add_parser("backup", help="make a consistent backup of a database")
    p_backup.add_argument("db", help="the live database to back up")
    p_backup.add_argument("--out", required=True, help="backup file to create (must not exist)")
    p_backup.add_argument("--max-schema", type=int, default=SCHEMA_VERSION,
                          help=f"newest schema this image opens (default {SCHEMA_VERSION}); "
                               "cannot exceed the schema this code supports")
    p_verify = sub.add_parser("verify", help="check a backup file")
    p_verify.add_argument("backup", help="the backup file to check")
    p_verify.add_argument("--max-schema", type=int, default=SCHEMA_VERSION,
                          help=f"newest schema this image opens (default {SCHEMA_VERSION}); "
                               "cannot exceed the schema this code supports")
    p_restore = sub.add_parser("restore", help="install a verified backup as the database")
    p_restore.add_argument("backup", help="the backup file to restore from")
    p_restore.add_argument("--db", required=True, help="database path to install at")
    p_restore.add_argument("--force", action="store_true",
                           help="replace an existing database at --db, keeping the prior database aside")
    p_restore.add_argument("--max-schema", type=int, default=SCHEMA_VERSION,
                           help=f"newest schema this image opens (default {SCHEMA_VERSION}); "
                                "cannot exceed the schema this code supports")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.max_schema < 1 or args.max_schema > SCHEMA_VERSION:
        print(f"board_backup: --max-schema must be between 1 and {SCHEMA_VERSION} "
              "(the newest schema this code supports)", file=sys.stderr)
        return 2
    try:
        if args.command == "backup":
            summary = backup(args.db, args.out, max_schema=args.max_schema)
            print(_summary_line("backed up", args.out, summary))
            print(f"sha256 {args.out}: {sha256(args.out)}")
        elif args.command == "verify":
            summary = inspect(args.backup, max_schema=args.max_schema)
            print(_summary_line("verified", args.backup, summary))
            print(f"sha256 {args.backup}: {sha256(args.backup)}")
        else:
            summary = restore(args.backup, args.db, force=args.force, max_schema=args.max_schema)
            print(_summary_line("restored", args.db, summary))
    except BackupError as exc:
        print(f"board_backup: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
