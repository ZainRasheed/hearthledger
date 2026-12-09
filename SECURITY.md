# Security and data handling

This repository is **public**. It holds code and documentation only.

## What never goes into git

- Bank statements, transaction rows, the ledger database, exports
- Account numbers, IFSC codes, PAN, UPI handles, phone numbers, personal email addresses
- Passwords, app passwords, API keys, tokens, WhatsApp session files

## Where things live instead

| What | Where |
|---|---|
| Ledger database, downloaded statements, local config | `~/.hearthledger/` (outside every repo) |
| Gmail app password, statement PDF password, other secrets | macOS keychain; config refers to entries **by name only** |
| Per-agent secrets for Hermes | the agent profile's `.env` under `~/.hermes/profiles/<agent>/` (never committed) |
| Test data | generated, synthetic fixtures only |

Account numbers are stored masked (last 4 digits), even in the local database.

## Guardrails

1. `.gitignore` blocks databases, statements, exports and `.env` files.
2. A **pre-commit hook** runs [gitleaks](https://github.com/gitleaks/gitleaks) with the rules in
   `.gitleaks.toml` (default secret rules plus Indian banking and personal-data rules).
   Enable it once per clone:

   ```bash
   git config core.hooksPath scripts/hooks
   ```

3. **CI** (`.github/workflows/secret-scan.yml`) scans the full history on every push and pull request.
4. **GitHub secret scanning and push protection** are enabled on the repository.

## If something leaks

Treat it as compromised: rotate the secret first (new app password, new token), then remove it
from history. Deleting it in a later commit is not enough on a public repo.

## Reporting

Open a private security advisory on this repository (Security → Advisories) rather than a public issue.
