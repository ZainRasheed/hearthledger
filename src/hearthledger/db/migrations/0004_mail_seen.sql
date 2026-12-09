-- Emails the Postman has already handled (downloaded, duplicate, or reported as a problem), so each
-- statement email is processed once. Holds the Message-ID only: no addresses or subjects.
CREATE TABLE mail_seen (
  msgid      TEXT PRIMARY KEY,
  source_id  TEXT NOT NULL REFERENCES statement_sources,
  outcome    TEXT NOT NULL CHECK (outcome IN ('stored','duplicate','problem')),
  seen_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
