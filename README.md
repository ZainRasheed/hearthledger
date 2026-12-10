# HearthLedger

A personal and household **ledger manager**. It collects bank statements, turns them into one clean
ledger, and lets people share chosen accounts into groups.

- A user has many bank accounts.
- Users create and join groups, and choose which of their accounts are visible in each group.
- Transactions are deduplicated, tagged and summarised. Transfers are linked: between a user's own
  accounts, between users, and payments made on someone's behalf.

The work is done by five local AI agents running on Hermes Agent with a local model. Their definitions live in the companion repo [hearthledger-agents](https://github.com/ZainRasheed/hearthledger-agents).

| Agent | Job |
|---|---|
| Onboarder | Sets up users, accounts and groups; requests statements |
| Postman | Sets up email access; downloads statements |
| Blacksmith | Parses statements into the ledger; dedupes; links transfers |
| Summarizer | Tags and summarises; asks users on WhatsApp when unsure |
| Steward | Orchestrates the pipeline; monitors and rates every run |

## Status

| Phase | Scope | State |
|---|---|---|
| 0 | Repos and leak guardrails | done |
| 1 | Requirements, data flow diagram, HLD, LLD ([docs](docs/)) | done |
| 2 | Ledger core: schema, CLI, tests | done |
| 3 | Blacksmith: statement store, profile-driven parser, balance checks | done |
| 4 | Postman: read-only mailbox fetch with sender authentication ([LLD §3.2](docs/lld.md)) | done |
| 5 | Summarizer: rule/history tagging, batched WhatsApp questions, monthly report ([LLD §5.5](docs/lld.md)) | in review |
| 6–7 | Onboarder, Steward | planned |

## Development

The ledger core uses only the Python standard library (Python 3.11 or newer). Reading PDF
statements needs the optional, pinned `pdf` extra: `pip install -r requirements-pdf.txt`.
New banks need a profile file, not code: see [docs/adding-a-bank.md](docs/adding-a-bank.md).

```bash
git config core.hooksPath scripts/hooks              # leak check on every commit
PYTHONPATH=src python3 -W error -m unittest discover -s tests -t .
bin/hearthledger init                                # creates ~/.hearthledger (private)
bin/hearthledger --help
```

## Data and secrets

Nothing personal is stored in this repo. See [SECURITY.md](SECURITY.md). After cloning:

```bash
git config core.hooksPath scripts/hooks
```

## License

[MIT](LICENSE)
