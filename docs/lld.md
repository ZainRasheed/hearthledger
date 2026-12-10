# Low-level design

Status: draft for review (Phase 1). Read with [HLD](hld.md). Names here are the contract for
Phases 2–7; changes to them go through a PR that updates this file.

## 1. Locations and config

| Path | Contents | In git? |
|---|---|---|
| `~/.hearthledger/ledger.db` | SQLite database | never |
| `~/.hearthledger/statements/<bank>/<account_id>/<yyyy-mm>/<sha256>.pdf` | downloaded statements, named by hash | never |
| `~/.hearthledger/config.local.toml` | mailbox host/user, keychain service names, schedule | never |
| `~/.hearthledger/salt` | random salt for hashing UPI handles (mode 600) | never |
| `~/.hearthledger/venv/` | Python 3.14 environment for the CLI | never |
| `config.example.toml` (repo) | the same file with placeholder values | yes |

See [`config.example.toml`](../config.example.toml). Values are TOML (read with the standard
library's `tomllib`).

A `keychain:<service>` ref is resolved at use time with `security find-generic-password -s <service> -w`.
Resolved values are never logged, printed, written to the database or passed to a model.

## 2. Schema (SQLite, v1)

Conventions: ISO 8601 dates (`YYYY-MM-DD`), money as integer **paise** (`amount_minor`), signed
(credit +, debit −), UTC timestamps, `actor` = agent profile name or `user:<user_id>`.

```mermaid
erDiagram
    users ||--o{ bank_accounts : owns
    banks ||--o{ bank_accounts : holds
    users ||--o{ group_members : joins
    groups ||--o{ group_members : has
    groups ||--o{ group_accounts : includes
    bank_accounts ||--o{ group_accounts : "shared into"
    bank_accounts ||--o{ statement_sources : "arrives via"
    bank_accounts ||--o{ statements : has
    statements ||--o{ transactions : contains
    bank_accounts ||--o{ transactions : has
    counterparties ||--o{ transactions : "paid / paid by"
    transactions ||--o{ transaction_tags : tagged
    tags ||--o{ transaction_tags : labels
    transactions ||--o{ transfer_links : "out side"
    transactions ||--o{ transfer_links : "in side"
    transactions ||--o{ assumptions : about
    transactions ||--o{ questions : about
    runs ||--o{ stage_runs : has
```

```sql
CREATE TABLE users (
  user_id      TEXT PRIMARY KEY,            -- short slug, e.g. 'u_ab12'
  display_name TEXT NOT NULL,
  whatsapp_ref TEXT,                         -- keychain ref or Hermes contact id, never a raw number
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE banks (
  bank_id TEXT PRIMARY KEY,                  -- 'axis', 'hdfc', ...
  name    TEXT NOT NULL
);

CREATE TABLE bank_accounts (
  account_id   TEXT PRIMARY KEY,             -- 'acc_<random>'; never derived from a name or number
  user_id      TEXT NOT NULL REFERENCES users,
  bank_id      TEXT NOT NULL REFERENCES banks,
  last4        TEXT NOT NULL CHECK (length(last4) = 4),   -- masked; full number never stored
  label        TEXT,                          -- 'Salary', 'Joint'
  kind         TEXT NOT NULL DEFAULT 'savings', -- savings | current | credit_card
  active       INTEGER NOT NULL DEFAULT 1,
  UNIQUE (user_id, bank_id, last4)
);

CREATE TABLE groups (
  group_id   TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  whatsapp_group_ref TEXT,                    -- Hermes chat id of the group, if any
  created_by TEXT NOT NULL REFERENCES users,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE group_members (
  group_id  TEXT NOT NULL REFERENCES groups,
  user_id   TEXT NOT NULL REFERENCES users,
  role      TEXT NOT NULL DEFAULT 'member',   -- owner | member
  joined_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (group_id, user_id)
);

-- U3: which of a member's accounts are visible in the group
CREATE TABLE group_accounts (
  group_id   TEXT NOT NULL,
  account_id TEXT NOT NULL REFERENCES bank_accounts,
  shared_by  TEXT NOT NULL,
  shared_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (group_id, account_id),
  FOREIGN KEY (group_id, shared_by) REFERENCES group_members (group_id, user_id)
);

CREATE TABLE statement_sources (
  source_id   TEXT PRIMARY KEY,
  account_id  TEXT NOT NULL REFERENCES bank_accounts,
  method      TEXT NOT NULL,                  -- email_subscription | sms_request | manual_request
  sender      TEXT,                           -- e.g. bank statement sender address
  subject_re  TEXT,
  cadence     TEXT,                           -- monthly | weekly | on_demand
  last_seen_at TEXT
);

CREATE TABLE statements (
  statement_id TEXT PRIMARY KEY,
  account_id   TEXT NOT NULL REFERENCES bank_accounts,
  source_id    TEXT REFERENCES statement_sources,
  email_msgid  TEXT,                          -- RFC 822 Message-ID (stable, unlike IMAP UIDs)
  file_sha256  TEXT NOT NULL UNIQUE,
  file_path    TEXT NOT NULL,
  period_from  TEXT,
  period_to    TEXT,
  opening_minor INTEGER,
  closing_minor INTEGER,
  status       TEXT NOT NULL DEFAULT 'received', -- see §6
  status_detail TEXT,
  received_at  TEXT NOT NULL,
  parsed_at    TEXT
);

CREATE TABLE counterparties (
  counterparty_id TEXT PRIMARY KEY,
  kind     TEXT NOT NULL DEFAULT 'unknown',   -- merchant | person | own_account | app_user | bank | unknown
  name     TEXT NOT NULL,                     -- normalised display name
  upi_handle_hash TEXT,                       -- sha256 of the handle, for matching without storing it in clear
  user_id  TEXT REFERENCES users,             -- set when kind in (own_account, app_user)
  account_id TEXT REFERENCES bank_accounts    -- set when it is a known ledger account
);

CREATE TABLE transactions (
  tx_id         INTEGER PRIMARY KEY,
  account_id    TEXT NOT NULL REFERENCES bank_accounts,
  statement_id  TEXT REFERENCES statements,
  tx_date       TEXT NOT NULL,
  value_date    TEXT,
  amount_minor  INTEGER NOT NULL,             -- signed paise
  balance_minor INTEGER,
  channel       TEXT,                         -- upi | neft | imps | rtgs | card | atm | cheque | charge | interest | other
  reference     TEXT,                         -- UTR / RRN / cheque no
  narration_raw TEXT NOT NULL,
  counterparty_id TEXT REFERENCES counterparties,
  summary       TEXT,                         -- ≤ 8 words
  description   TEXT,                         -- longer, optional
  state         TEXT NOT NULL DEFAULT 'new',  -- see §6
  dedupe_key    TEXT NOT NULL UNIQUE,
  created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_by    TEXT,
  updated_at    TEXT
);
CREATE INDEX tx_account_date ON transactions (account_id, tx_date);
CREATE INDEX tx_amount_date  ON transactions (abs(amount_minor), tx_date);
CREATE INDEX tx_reference    ON transactions (reference);

CREATE TABLE tags (
  tag   TEXT PRIMARY KEY,                     -- 'groceries', 'transfer:self'
  kind  TEXT NOT NULL DEFAULT 'category',     -- category | system
  label TEXT
);

CREATE TABLE transaction_tags (
  tx_id      INTEGER NOT NULL REFERENCES transactions,
  tag        TEXT NOT NULL REFERENCES tags,
  source     TEXT NOT NULL,                   -- rule | history | model | user | linker
  confidence REAL NOT NULL DEFAULT 1.0,
  actor      TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (tx_id, tag)
);

CREATE TABLE transfer_links (
  link_id     INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL,                  -- self_transfer | user_to_user | on_behalf
  out_tx_id   INTEGER REFERENCES transactions,  -- money leaving (debit)
  in_tx_id    INTEGER REFERENCES transactions,  -- money arriving (credit); NULL if other side unknown
  paid_tx_id  INTEGER REFERENCES transactions,  -- on_behalf only: the original payment to the merchant
  share_minor INTEGER,                        -- on_behalf only: part of paid_tx borne by the repayer
  confidence  REAL NOT NULL,
  status      TEXT NOT NULL DEFAULT 'proposed', -- proposed | confirmed | rejected
  actor       TEXT NOT NULL,
  evidence    TEXT,                           -- JSON: which rules matched
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE assumptions (
  assumption_id INTEGER PRIMARY KEY,
  tx_id      INTEGER NOT NULL REFERENCES transactions,
  field      TEXT NOT NULL,                   -- tag | summary | counterparty | link
  value      TEXT NOT NULL,
  reason     TEXT NOT NULL,
  confidence REAL NOT NULL,
  actor      TEXT NOT NULL,
  outcome    TEXT,                            -- kept | corrected (filled after user review)
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE questions (
  question_id INTEGER PRIMARY KEY,
  tx_id     INTEGER NOT NULL REFERENCES transactions,
  user_id   TEXT NOT NULL REFERENCES users,   -- who is asked
  channel   TEXT NOT NULL DEFAULT 'whatsapp',
  batch_id  TEXT NOT NULL,                    -- one message = one batch
  asked_at  TEXT NOT NULL,
  answer    TEXT,
  answered_at TEXT
);

CREATE TABLE runs (
  run_id     TEXT PRIMARY KEY,
  trigger    TEXT NOT NULL,                   -- cron | manual
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status     TEXT NOT NULL DEFAULT 'running'  -- running | ok | partial | failed
);

CREATE TABLE stage_runs (
  stage_run_id INTEGER PRIMARY KEY,
  run_id     TEXT NOT NULL REFERENCES runs,
  stage      TEXT NOT NULL,                   -- onboard | fetch | parse | tag | monitor
  agent      TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status     TEXT NOT NULL,                   -- ok | skipped | needs_attention | failed
  items_in   INTEGER, items_out INTEGER,
  model_calls INTEGER DEFAULT 0, model_seconds REAL DEFAULT 0,
  tokens_in  INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
  error      TEXT,
  rating     INTEGER,                         -- 1..5, set by Steward (§8)
  rating_reasons TEXT                         -- JSON
);

CREATE TABLE schema_version (version INTEGER NOT NULL);
```

Migrations: numbered SQL files `src/hearthledger/db/migrations/NNNN_name.sql`, applied in order
inside a transaction; `schema_version` holds the last applied number.

## 3. Bank profiles (data, not code)

A bank is described by a TOML **profile**, not a Python module. One generic parser
(`statement_parser.py`) reads every bank's statement using its profile, so adding a bank means adding
one file. See [adding-a-bank.md](adding-a-bank.md).

Profiles are looked up in `~/.hearthledger/banks/<bank_id>.toml` first (to try a new bank locally),
then in the package (`src/hearthledger/banks/<bank_id>.toml`, committed once it works).

```toml
bank_id = "axis"
name = "Axis Bank"
password_ref = "keychain:hearthledger-axis-pdf"   # config [banks.axis] pdf_password_ref overrides

[detect]
any_text = ["axis bank"]                 # the statement must contain one of these

[period]
regex = 'period from (?P<from>\S+) to (?P<to>\S+)'

[table]
amount_style = "split"                   # "split": debit + credit columns; "signed": amount (+ drcr)
opening_row = '^opening balance'
closing_row = '^closing balance'
skip_rows = ['^total\b']

[table.columns]                          # header names, matched case- and punctuation-insensitively
date = ["date", "tran date"]
narration = ["transaction details", "particulars"]
reference = ["chq no"]                   # optional
debit = ["withdrawal"]
credit = ["deposits"]
balance = ["balance"]
# signed style instead: amount = [...], drcr = [...]
```

**How the generic parser reads a statement**

1. `pdf.py` turns the PDF into pages of text and tables. It is the only module that needs the optional
   `pdf` extra. An encrypted PDF is retried once with the password from the keychain entry the profile
   or config names.
2. A row whose cells match the profile's column names is the **header**. It may repeat on every page.
   A later table without a header continues the transaction table only if it has the same width.
3. Rows before the header are ignored. The opening/closing balance rows are found by regex. Everything
   after the closing row (interest summaries, legends) is ignored.
4. A row without a valid date and without an amount is a wrapped line: its narration is appended to the
   previous row.
5. Narration is split into channel, reference and counterparty by the shared **rail rules** in
   `src/hearthledger/rails.toml` (UPI, IMPS, NEFT, RTGS, ACH, ATM, card, interest, charges). Narration
   formats follow the payment rail more than the bank, so most new banks need no new rule.
6. **Checks.** The running balance starts from the statement's opening balance and carries across
   rows that print no balance; every printed balance must match it, and opening plus all rows must
   equal the closing balance. A profile that names an opening/closing row must find it. A dated
   table after the header that isn't a continuation (different width, no header) fails the
   statement rather than being skipped. Any mismatch marks the statement `unbalanced` or
   `parse_failed`; nothing is ingested from a statement that fails.
7. **Account check.** If the profile has `[account] regex`, the printed account number's last 4
   characters must equal the account's `last4`, so a statement added under the wrong account fails.
8. **Messages** in `status_detail` name row numbers, dates and profile keys only — never narration,
   names or amounts — because they reach agents and their deliveries.

```python
@dataclass
class ParsedStatement:
    rows: list[dict]          # tx_date, amount_minor (signed), balance_minor, narration, reference,
                              # channel, counterparty, counterparty_kind
    period_from: str | None
    period_to: str | None
    opening_minor: int | None
    closing_minor: int | None
    warnings: list[str]
```

A bank whose layout the generic parser genuinely cannot express (e.g. no tables at all) may later get
a small Python hook named in its profile. None needs one so far.

### 3.1 Statement store

`hearthledger statement add FILE --account ID` hashes the file (sha256), copies it to
`~/.hearthledger/statements/<bank>/<account_id>/<sha[:16]>.pdf` (folders 700, file 600) and records it
as `received`. The same file twice returns the first statement with `duplicate: true`; the same file
under a different account is an error. The hash is of the stored bytes, and the row is written before
the file gets its final name, so a failure leaves no orphan.
`hearthledger parse` parses every `received` statement (`--retry` also retries `parse_failed` and
`unbalanced`) and exits 2 if any failed. An unexpected error marks only that statement `parse_failed`
and the batch continues. A `parsed` statement is never parsed again: an edited profile could join
wrapped lines differently and so produce new dedupe keys (§4) for the same transactions. Counterparties are created or reused by (kind, name, case-
insensitive) and linked to each row.

### 3.2 Fetching statement emails (Postman)

`hearthledger fetch [--account A] [--since YYYY-MM-DD] [--recheck]` walks every `email_subscription`
source:

1. **Rules.** Sender domains, a subject regex and plain subject words (`subject_search`) come from
   the bank profile's `[email]` table. A source's own `sender` (a domain or a full address) and
   `subject_re` override them. The sender's parsed address must be in one of the domains exactly or
   a subdomain (a sender at `axis.bank.in.evil.test` does not match).
2. **Sender authentication.** The `From` header can be forged, so the email must also pass DKIM or
   DMARC for one of those domains. Only the **topmost** `Authentication-Results` header is trusted,
   because the receiving server adds it last. It must come from `mailbox.authserv_id`, which defaults
   to `mx.google.com` for Gmail. A failure is reported as a problem and the email is ignored.
3. **One account per email.** If an email matches the rules of more than one source (two accounts at
   one bank sharing a mailbox), nothing is stored and a problem asks for a `--subject-re` per source.
4. **Mailbox.** IMAP over TLS, connecting over IPv4 first with 10 s per address. The password comes
   from the keychain entry named by `mailbox.password_ref`. The folder is selected **read-only** and
   messages are fetched with `BODY.PEEK`, so nothing is deleted, moved or marked read. The server
   filters by date, sender and subject words; headers and sizes come in batches of 200.
5. **Window.** First run: the last 400 days. Later runs: from 7 days before the source's
   `last_seen_at`. A `Date` header in the future counts as today. `--since` looks further back.
6. **Once per email and source.** `mail_seen (msgid, source_id)` records each handled email
   (`stored`, `duplicate` or `problem`). The row is written only after **all** of the email's
   attachments were handled, so a run that dies midway retries the email; files already stored then
   come back as duplicates (§3.1). A missing or malformed Message-ID is replaced by a hash of the
   date, sender and subject. `--recheck` looks at handled emails again.
7. **Attachments.** Every leaf part counts, including nested multiparts and forwarded emails: PDFs
   (must start with `%PDF-`) and PDFs inside ZIPs. Limits: 60 MB per email (checked before
   downloading), 25 MB per PDF, 50 PDFs per zip, 100 MB of PDFs per email.
8. **Failures.**
   - An unreadable email (broken zip, odd encoding) is reported with the error's type name only, and
     the fetch carries on with the other emails.
   - A mailbox, network or database error stops the run and marks nothing, so the next run retries.
   - Any problem makes the command exit 2.
9. **Output** lists statement ids and counts only: no addresses, subjects or message ids. Unexpected
   errors show only their type (`HEARTHLEDGER_DEBUG=1` shows the details), because their text could
   quote email content.

`hearthledger mailbox check` logs in and counts matching emails without downloading.

`hearthledger config set KEY VALUE` edits `config.local.toml` (mode 600) for a fixed list of keys:
- Password settings accept only `keychain:<service>` names.
- Values may not contain control characters or line breaks.
- `mailbox.host` must be a well-known provider, because the app password is sent there. Any other host
  the user writes into the file by hand.
- The new file is parsed back before it replaces the old one, so a bad value can't lock commands out.
- Comments in the file are not kept.

Every CLI command first applies pending migrations (they only add). Each migration takes the write
lock (`BEGIN IMMEDIATE`) and re-checks the version, so two commands starting together don't collide.

## 4. Dedupe

```
dedupe_key = sha256(account_id | tx_date | amount_minor | balance_minor | norm(narration_raw) | reference)
norm = lowercase, collapse whitespace, strip punctuation
```

- `balance_minor` separates two identical same-day payments (two ₹40 teas), because the running
  balance differs.
- If a statement has no balance column, `balance_minor` is replaced by the row's ordinal among
  identical rows on that date in that statement. This is stable across overlapping statements only if
  both contain the whole day; the validator (§6) flags partial-day overlaps.
- Insert is `INSERT ... ON CONFLICT(dedupe_key) DO NOTHING`; the count of skipped rows is reported.
- The statement file itself is deduped by `file_sha256` before parsing.

## 5. Transfer linking

Runs after each ingest, over rows from the last 60 days.

### 5.1 Candidate pairs
A debit `o` and a credit `i` form a candidate when:
- `-o.amount_minor == i.amount_minor`
- `|o.tx_date − i.tx_date| ≤ 2 days`
- both accounts are in the ledger

### 5.2 Score
| Evidence | Points |
|---|---|
| Same `reference` (UTR/RRN) on both sides | +0.6 |
| Same day | +0.2 |
| Narration of one side names the other account's last4 or owner | +0.2 |
| Channel is a transfer rail (UPI, NEFT, IMPS, RTGS) on both | +0.1 |
| Exactly one candidate on each side | +0.1 |

`confidence = min(1, sum)`. ≥ 0.8 → `status=confirmed`, actor `linker`. 0.5–0.8 → `proposed`, goes to
the Summarizer's questions. < 0.5 → dropped. Pairs are assigned best-first, each row used once.
A pair a user **rejected** is never proposed again; rejecting a link removes its system tags, and
on-behalf shares that rest on a rejected transfer stop counting.

### 5.3 Kind
| Out account owner | In account owner | kind |
|---|---|---|
| same user | same user | `self_transfer` |
| user A | user B | `user_to_user` |

A transfer to a known user whose account is **not** in the ledger (only one side visible) is stored with
`in_tx_id = NULL` and `kind=user_to_user`, matched through `counterparties.user_id`.

System tags `transfer:self` and `transfer:user` are added to both sides so they can be filtered like any
tag. Linked rows are excluded from spend and income totals.

### 5.4 On-behalf payments
Example: user 1 pays shop A ₹1,200 (`p`); two days later user 2 sends user 1 ₹1,200 (`o` → `i`).

1. The pair `o → i` is linked as `user_to_user`.
2. The Summarizer asks about an `on_behalf` link when a `user_to_user` credit to user 1 follows
   (≤ 30 days) a merchant debit by user 1 whose amount is ≥ the transfer. §5.5 says how the debit is
   picked.
3. **Never auto-confirmed.** The Summarizer asks: "Was user 2's ₹1,200 on 12 Nov for Shop A
   (₹1,200, 10 Nov)?" A yes creates the link with `paid_tx_id = p`, `share_minor = 1200_00`.
4. Partial repayment (Q2): `share_minor` = transfer amount by default; the user may answer with another
   amount. The shares drawn on one transfer never exceed it, and the shares of one payment never
   exceed the payment.

Effective spend (view `v_effective_spend`):
- user 1 bears `p.amount − share_minor`;
- user 2 bears `share_minor`, under p's tag and merchant;
- the transfer `o/i` counts as neither spend nor income.

### 5.5 Tagging, questions and the period report (Summarizer)

**Without the model** (`tag auto`, run first):
- **Rules.** The bank rail settles the tag:

  | Rail | Direction | Tag | Confidence |
  |---|---|---|---|
  | interest | credit | `income` | 0.95 |
  | charge | debit | `fees` | 0.95 |
  | atm | debit | `cash` | 0.95 |

  A rule also needs a strict, anchored narration pattern (e.g. `Int.Pd`, `CHGS`/`GST`, a leading
  `ATM`). The rail classifier is loose, so "…PREPAID RECHARGE" or "…SPRINT PD LTD" are left for the
  model instead.
- **History.** Only earlier rows of the **same person's accounts, same counterparty and direction**
  count. Transfer rows are left out. Summaries are never copied. Two cases settle a tag:
  - The same person confirmed the counterparty's tag before: confidence 0.9. For a counterparty of
    kind `person` the amount must also be within 10%, since payments to people vary.
  - For non-person counterparties only: at least 3 earlier rows, all with the same tags, each from
    the user, a rule, or the model at 0.8 or more: confidence 0.7. Tags made by history never count
    as evidence, so guesses can't snowball.
  - Anything else is left for the model.
- Answers become history for that person only, so the same counterparty is rarely asked twice.

**With the model.** `pending` gives each row's counterparty, and from the same person's earlier rows
its `confirmed_tags` and `guessed_tags` (kept apart) and last summary.
The model returns a batch for `apply`: tags from the vocabulary, a summary of 8 words or fewer, a
confidence and a reason.

**Questions** (`ask compose --user U --group G`). These go into one numbered message, at most 10
items, sent in group G's chat. Only accounts U shared into G are asked about; an unshared account is
never mentioned. Order:
1. Proposed transfer links where U's account paid, and the receiving account (if any) is shared into
   G too. The payer is the one asked. A row in a proposed link isn't also asked as a tag.
2. On-behalf candidates (§5.4). For each confirmed `user_to_user` credit, take the best debit by the
   same user in the 30 days before it. It must be at least the transfer amount and paid to a merchant
   or unknown counterparty, and not already fully shared. The closest amount wins, then the closest
   date. The suggested share is the smaller of what's left on the transfer and what's left unshared
   on the payment. One payment is offered at most once per batch. The answer is yes, no, or the
   amount it covered. Each transfer is asked about only once.
3. Model guesses below `summarizer.ask_below_confidence`, which defaults to 0.6.

Each item stores the line that was shown. Asked rows go to `state=asked`. The message shows the date,
the amount, the counterparty name and the account as `label ••last4`. Names are cleaned first: UPI
handles become "UPI payee", runs of 5+ digits become "…", anything like `(ref q_…)` is removed, and
names are cut to 30 characters. It never shows raw narration or full numbers.

**Answers** (`ask answer --batch B --item N --by U` with `--tags`/`--summary`, `--keep`,
`--yes`/`--no` and `--amount`):
- Only U, the person the batch was for, can answer it.
- Flags must fit the item: tag items take tags, a note or keep; link items yes/no; on-behalf items
  yes/no and an amount.
- Tags or keep are applied as `source=user`, and the row becomes `confirmed`. The model's earlier
  guesses are marked `kept` or `corrected`; the Steward rates tag accuracy from this. `--keep` needs
  a guess to keep.
- A note alone sets the summary and leaves the guess a guess.
- A link answer needs the link still `proposed`; a yes also needs neither side linked elsewhere.
- Each item can be answered once.
- `ask cancel B` withdraws a batch nobody answered, for example one that couldn't be sent.
- `ask expire --days N` (the gate runs it with 7) withdraws questions unanswered for N days, so
  their rows can be asked again in a new batch.

**Period report** (`report --month YYYY-MM [--user|--group]`) gives:
- spend by tag, using effective spend (§5.4);
- income;
- the previous month's spend by tag;
- the 5 biggest spends;
- row counts by state.

The agent writes the prose from these numbers.

## 6. State machines

```mermaid
stateDiagram-v2
    [*] --> requested : Onboarder asks bank
    requested --> received : Postman downloads
    [*] --> received : arrived without a request
    received --> parsed : Blacksmith ok, balanced
    received --> parse_failed : 0 rows / unknown layout
    received --> unbalanced : opening + Σ ≠ closing
    parse_failed --> received : parser fixed, retry
    unbalanced --> received : parser fixed, retry
    parsed --> tagged : all rows tagged
    tagged --> confirmed : no open questions
```

```mermaid
stateDiagram-v2
    [*] --> new
    new --> assumed : Summarizer tags with confidence ≥ threshold
    new --> asked : low confidence or no history
    assumed --> asked : user flags it
    asked --> confirmed : user answers
    assumed --> confirmed : period closed with no correction
```

## 7. CLI contract

`hearthledger <command> [--json]`. With `--json`, stdout is one JSON object. Exit codes: `0` ok,
`2` needs attention (an agent should wake), `1` error.

| Command | Used by | Does |
|---|---|---|
| `init`, `migrate` | setup | create `~/.hearthledger` (mode 700), salt, database; upgrade it |
| `bank list` | anyone | supported banks |
| `user add`, `account add`, `group create`, `group join`, `group share`, `group unshare` | Onboarder | U1–U6 |
| `source add`, `source list` | Onboarder | statement sources |
| `ingest FILE --account A` | Blacksmith | insert parsed rows (JSON) with dedupe; all-or-nothing |
| `fetch [--account] [--since] [--recheck]` | Postman | download new statement emails → `statements` (§3.2) |
| `mailbox check [--account] [--since]` | Postman | log in, count matching emails, download nothing |
| `config set KEY VALUE`, `config show` | Postman, Onboarder | local settings; secrets only as keychain names |
| `statement add FILE --account A [--source] [--msgid]`, `statement list [--status]`, `statement layout S` | Postman, Blacksmith | private statement store (§3.1); listing never shows file paths; layout masks names and numbers |
| `parse [--statement S] [--retry]` | Blacksmith | parse received statements → `transactions` (§3) |
| `link [--days 60]` | Blacksmith | transfer linking (§5) |
| `tag auto` | Summarizer | tag rows that rules or history settle, no model (§5.5); exit 2 if rows are left |
| `pending --limit N` | Summarizer | untagged rows with counterparty history hints |
| `apply FILE` | Summarizer | tags, summaries, assumptions in one transaction |
| `ask compose --user U --group G`, `ask answer … --by U`, `ask list [--open]`, `ask show B`, `ask cancel B`, `ask expire --days N` | Summarizer | batched questions (§5.5) |
| `report --month YYYY-MM [--user\|--group]` | Summarizer | numbers for the month's summary |
| `health` | Steward | stuck statements, failed stages, overdue sources |
| `run start`, `run stage`, `run finish`, `run rate` | Steward, gates | runs and stage_runs |
| `spend [--group G \| --user U] [--from] [--to]` | anyone | effective spend and income by user and tag (§5.4) |

Every write command takes `--actor` (default: `$HEARTHLEDGER_ACTOR`, else `cli`).

Exit `2` (needs attention): `link` created proposed links; `pending` returned rows; `parse` had a
statement end `parse_failed` or `unbalanced`; `fetch` reported problems. Rows a user
confirmed can only be changed by a user; a model batch touching one is rejected whole.

## 8. Gate scripts and ratings

A gate script runs one CLI command, records a `stage_runs` row, and prints a final JSON line:

```json
{"wakeAgent": false}
{"wakeAgent": true, "context": {"stage": "parse", "statement_id": "st_9f2", "problem": "unbalanced", "diff_minor": 4000}}
```

Gate scripts live in hearthledger-agents under `profiles/<agent>/scripts/` and are installed into that
profile's own `scripts/` folder by `hermes profile install` (each profile has its own `HERMES_HOME`).
Recording `stage_runs` from the gates arrives with the Steward (Phase 7).

**Stage rating (1–5)**, computed by the Steward after each run:

| Signal | Effect |
|---|---|
| status `failed` | rating 1 |
| status `needs_attention` | max 3 |
| duration > 2× the 14-day median | −1 |
| Summarizer: share of rows asked > 30% | −1 |
| Summarizer: share of assumptions later corrected > 20% (rolling) | −1 |
| Blacksmith: any duplicate rows found by the nightly integrity check | −2 |

Ratings and reasons are stored on `stage_runs`. `hearthledger stats --runs` shows trends.

## 9. Errors and recovery

| Failure | Detected by | Result |
|---|---|---|
| Mailbox auth fails | Postman gate | wake Postman → tells the user the exact fix; run stops |
| Expected monthly statement missing (cadence + 5 days) | Steward `health` | one-line reminder to the user |
| PDF password wrong | Blacksmith gate | statement `parse_failed`, wake Blacksmith |
| Unknown layout / 0 rows / unbalanced | Blacksmith gate | wake Blacksmith → fixes plugin on a branch + PR, retries after merge |
| Model unreachable / timeout | Hermes | card stays `ready`; Steward reports after 2 failures |
| WhatsApp disconnected | Summarizer | questions stay unsent; Steward reports |

## 10. Testing

- Unit tests per module, with **synthetic** statements generated by `tests/fixtures/make_statement.py`
  (fake names, fake account numbers that fail the gitleaks rules' context, e.g. `XXXX1234`).
- Golden tests per bank plugin: synthetic PDF → expected `ParsedStatement` JSON.
- Linker tests: self transfer, user-to-user, one-sided, on-behalf full and partial, ambiguous pairs.
- Dedupe tests: overlapping statements, identical same-day rows, re-ingest.
- CI runs tests and the secret scan on every PR.
