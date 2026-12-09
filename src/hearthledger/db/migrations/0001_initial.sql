-- Schema v1. See docs/lld.md §2. Money is signed integer paise; dates are ISO 8601.

CREATE TABLE users (
  user_id      TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  whatsapp_ref TEXT,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE banks (
  bank_id TEXT PRIMARY KEY,
  name    TEXT NOT NULL
);

CREATE TABLE bank_accounts (
  account_id TEXT PRIMARY KEY,
  user_id    TEXT NOT NULL REFERENCES users,
  bank_id    TEXT NOT NULL REFERENCES banks,
  last4      TEXT NOT NULL CHECK (length(last4) = 4),
  label      TEXT,
  kind       TEXT NOT NULL DEFAULT 'savings' CHECK (kind IN ('savings','current','credit_card')),
  active     INTEGER NOT NULL DEFAULT 1,
  UNIQUE (user_id, bank_id, last4)
);

CREATE TABLE groups (
  group_id   TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  whatsapp_group_ref TEXT,
  created_by TEXT NOT NULL REFERENCES users,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE group_members (
  group_id  TEXT NOT NULL REFERENCES groups,
  user_id   TEXT NOT NULL REFERENCES users,
  role      TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner','member')),
  joined_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (group_id, user_id)
);

CREATE TABLE group_accounts (
  group_id   TEXT NOT NULL,
  account_id TEXT NOT NULL REFERENCES bank_accounts,
  shared_by  TEXT NOT NULL,
  shared_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (group_id, account_id),
  FOREIGN KEY (group_id, shared_by) REFERENCES group_members (group_id, user_id) ON DELETE CASCADE
);

CREATE TABLE statement_sources (
  source_id    TEXT PRIMARY KEY,
  account_id   TEXT NOT NULL REFERENCES bank_accounts,
  method       TEXT NOT NULL CHECK (method IN ('email_subscription','sms_request','manual_request')),
  sender       TEXT,
  subject_re   TEXT,
  cadence      TEXT,
  last_seen_at TEXT
);

CREATE TABLE statements (
  statement_id  TEXT PRIMARY KEY,
  account_id    TEXT NOT NULL REFERENCES bank_accounts,
  source_id     TEXT REFERENCES statement_sources,
  email_msgid   TEXT,
  file_sha256   TEXT NOT NULL UNIQUE,
  file_path     TEXT NOT NULL,
  period_from   TEXT,
  period_to     TEXT,
  opening_minor INTEGER,
  closing_minor INTEGER,
  status        TEXT NOT NULL DEFAULT 'received' CHECK (status IN
                  ('requested','received','parsed','parse_failed','unbalanced','tagged','confirmed')),
  status_detail TEXT,
  received_at   TEXT NOT NULL,
  parsed_at     TEXT
);

CREATE TABLE counterparties (
  counterparty_id TEXT PRIMARY KEY,
  kind       TEXT NOT NULL DEFAULT 'unknown' CHECK (kind IN
               ('merchant','person','own_account','app_user','bank','unknown')),
  name       TEXT NOT NULL,
  upi_handle_hash TEXT,
  user_id    TEXT REFERENCES users,
  account_id TEXT REFERENCES bank_accounts
);

CREATE TABLE transactions (
  tx_id           INTEGER PRIMARY KEY,
  account_id      TEXT NOT NULL REFERENCES bank_accounts,
  statement_id    TEXT REFERENCES statements,
  tx_date         TEXT NOT NULL,
  value_date      TEXT,
  amount_minor    INTEGER NOT NULL,
  balance_minor   INTEGER,
  channel         TEXT,
  reference       TEXT,
  narration_raw   TEXT NOT NULL,
  counterparty_id TEXT REFERENCES counterparties,
  summary         TEXT,
  description     TEXT,
  state           TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new','assumed','asked','confirmed')),
  dedupe_key      TEXT NOT NULL UNIQUE,
  created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_by      TEXT,
  updated_at      TEXT
);
CREATE INDEX tx_account_date ON transactions (account_id, tx_date);
CREATE INDEX tx_amount_date  ON transactions (abs(amount_minor), tx_date);
CREATE INDEX tx_reference    ON transactions (reference);

CREATE TABLE tags (
  tag   TEXT PRIMARY KEY,
  kind  TEXT NOT NULL DEFAULT 'category' CHECK (kind IN ('category','system')),
  label TEXT
);

CREATE TABLE transaction_tags (
  tx_id      INTEGER NOT NULL REFERENCES transactions,
  tag        TEXT NOT NULL REFERENCES tags,
  source     TEXT NOT NULL CHECK (source IN ('rule','history','model','user','linker')),
  confidence REAL NOT NULL DEFAULT 1.0,
  actor      TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (tx_id, tag)
);

CREATE TABLE transfer_links (
  link_id     INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN ('self_transfer','user_to_user','on_behalf')),
  out_tx_id   INTEGER REFERENCES transactions,
  in_tx_id    INTEGER REFERENCES transactions,
  paid_tx_id  INTEGER REFERENCES transactions,
  share_minor INTEGER,
  confidence  REAL NOT NULL,
  status      TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','confirmed','rejected')),
  actor       TEXT NOT NULL,
  evidence    TEXT,
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE assumptions (
  assumption_id INTEGER PRIMARY KEY,
  tx_id      INTEGER NOT NULL REFERENCES transactions,
  field      TEXT NOT NULL CHECK (field IN ('tag','summary','counterparty','link')),
  value      TEXT NOT NULL,
  reason     TEXT NOT NULL,
  confidence REAL NOT NULL,
  actor      TEXT NOT NULL,
  outcome    TEXT CHECK (outcome IN ('kept','corrected')),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE questions (
  question_id INTEGER PRIMARY KEY,
  tx_id       INTEGER NOT NULL REFERENCES transactions,
  user_id     TEXT NOT NULL REFERENCES users,
  channel     TEXT NOT NULL DEFAULT 'whatsapp',
  batch_id    TEXT NOT NULL,
  asked_at    TEXT NOT NULL,
  answer      TEXT,
  answered_at TEXT
);

CREATE TABLE runs (
  run_id      TEXT PRIMARY KEY,
  trigger     TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','partial','failed'))
);

CREATE TABLE stage_runs (
  stage_run_id INTEGER PRIMARY KEY,
  run_id     TEXT NOT NULL REFERENCES runs,
  stage      TEXT NOT NULL,
  agent      TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status     TEXT NOT NULL CHECK (status IN ('ok','skipped','needs_attention','failed')),
  items_in   INTEGER,
  items_out  INTEGER,
  model_calls   INTEGER DEFAULT 0,
  model_seconds REAL DEFAULT 0,
  tokens_in  INTEGER DEFAULT 0,
  tokens_out INTEGER DEFAULT 0,
  error      TEXT,
  rating     INTEGER CHECK (rating BETWEEN 1 AND 5),
  rating_reasons TEXT
);
