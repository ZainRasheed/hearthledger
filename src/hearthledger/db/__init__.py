"""SQLite connection and numbered SQL migrations (docs/adr/0001-sqlite.md)."""

from importlib import resources
import re
import sqlite3

_MIGRATION = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None)  # explicit transactions only
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def schema_version(conn):
    try:
        row = conn.execute("SELECT max(version) FROM schema_version").fetchone()
    except sqlite3.OperationalError:
        return 0
    return row[0] or 0


def _migrations():
    found = []
    for item in resources.files("hearthledger.db").joinpath("migrations").iterdir():
        m = _MIGRATION.match(item.name)
        if m:
            found.append((int(m.group(1)), item.read_text()))
    return sorted(found)


def migrate(conn):
    """Apply pending migrations in order, each in its own transaction. Returns versions applied."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    current = schema_version(conn)
    applied = []
    for version, sql in _migrations():
        if version <= current:
            continue
        conn.execute("BEGIN IMMEDIATE")         # take the write lock, then re-check: another process
        try:                                    # may have applied it since we read `current`
            done = conn.execute("SELECT coalesce(max(version), 0) FROM schema_version").fetchone()[0]
            if version <= done:
                conn.execute("COMMIT")
                continue
            for stmt in _split(sql):
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        applied.append(version)
    return applied


def _split(sql):
    """Split a migration file into statements (no triggers or ';' inside strings in our files)."""
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]
