# ADR 0001: SQLite as the ledger database

- Status: proposed
- Date: 2026-12-09

## Context
One machine, a handful of users, thousands of transactions a year. Five agents read and write, but
one at a time (one model slot, kanban `max_in_progress: 1`). The previous prototype already used SQLite.

## Options
| Option | For | Against |
|---|---|---|
| **SQLite** | zero setup, one file, easy backup, transactional, fine at this size | single writer (not a problem here) |
| PostgreSQL | concurrency, roles | a server to run and secure for one person's data |
| Plain files (CSV/JSON) | trivial | no constraints, no dedupe guarantees, painful joins |

## Decision
SQLite at `~/.hearthledger/ledger.db`, WAL mode, foreign keys on, numbered SQL migrations.

## Consequences
- Backups are a file copy (`sqlite3 .backup`), kept outside git.
- If HearthLedger ever becomes multi-machine, migrate to PostgreSQL; the CLI is the only writer, so the
  change is contained.
