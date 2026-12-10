-- Emails the Postman has already handled (downloaded, duplicate, or reported as a problem), so each
-- statement email is processed once per source. An email is recorded only after all of its
-- attachments were handled. Holds the Message-ID (or a hash stand-in) only: no addresses or subjects.
CREATE TABLE mail_seen (
  msgid      TEXT NOT NULL,
  source_id  TEXT NOT NULL REFERENCES statement_sources,
  outcome    TEXT NOT NULL CHECK (outcome IN ('stored','duplicate','problem')),
  seen_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (msgid, source_id)
);
