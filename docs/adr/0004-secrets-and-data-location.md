# ADR 0004: Where secrets and data live

- Status: accepted (implemented in Phase 0)
- Date: 2026-12-09

## Context
Both repositories are public. The project handles bank statements, account numbers, a mailbox password
and a WhatsApp session.

## Decision
- **Data** (database, statements, local config) lives in `~/.hearthledger/`, outside every repo.
- **Secrets** live in the macOS keychain. Config and code refer to them as `keychain:<service>`.
  Hermes per-profile secrets go in the profile's `.env`, which is never committed.
- **Account numbers** are stored masked (last 4); UPI handles are stored hashed.
- **Guardrails**: `.gitignore`, a gitleaks pre-commit hook with banking/PII rules, a CI full-history
  scan, and GitHub secret scanning with push protection.
- **Test data** is synthetic only.

## Consequences
- A fresh clone can't see any real data, by construction.
- A leak is treated as compromise: rotate first, then rewrite history.
