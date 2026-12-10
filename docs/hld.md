# High-level design

Status: draft for review (Phase 1). Read with [requirements](requirements.md) and [data flow](dfd.md).

## 1. Overview

HearthLedger has two halves:

- **Ledger core** (this repo): a Python package and CLI that owns the database, the bank plugins
  (email rules, parsers), dedupe and transfer linking. It is deterministic and fully tested.
- **Agents** ([hearthledger-agents](https://github.com/ZainRasheed/hearthledger-agents)): five Hermes
  profiles that run the core on a schedule, talk to users, and use the local model only where
  judgement is needed.

The core never calls a model. Agents never touch the database directly; they go through the CLI.

## 2. Components

```mermaid
flowchart TB
    subgraph mac["Owner's Mac"]
        subgraph hermes["Hermes gateway (one process, all profiles)"]
            ON["Onboarder<br/>bank-account-clerk"]
            PO["Postman<br/>bank-postman"]
            BS["Blacksmith<br/>bank-blacksmith"]
            SU["Summarizer<br/>bank-summarizer"]
            ST["Steward<br/>bank-steward-orchestrator"]
            KB[("Kanban<br/>~/.hermes/kanban.db")]
            CR["Scheduler (cron)"]
            WA["WhatsApp adapter"]
        end
        LMS["LM Studio<br/>Qwen 4 35B-A3B, 128K, 1 slot"]
        CORE["hearthledger CLI<br/>(ledger core)"]
        DB[("~/.hearthledger/ledger.db")]
        FS[("~/.hearthledger/statements/")]
        KC[("macOS keychain")]
    end
    MAIL["Mailbox (IMAP)"]
    WAPP["WhatsApp servers"]

    CR --> ST
    ST --> KB
    KB --> PO & BS & SU
    ON & PO & BS & SU & ST --> CORE
    ON & PO & BS & SU & ST -.-> LMS
    CORE --> DB & FS
    CORE --> KC
    CORE --> MAIL
    SU --> WA --> WAPP
```

| Component | Responsibility | Talks to |
|---|---|---|
| Ledger core | Schema and migrations, bank plugins, ingest, dedupe, transfer linking, queries, metrics writes | SQLite, statement store, keychain, IMAP |
| Onboarder | Conversation to set up users, accounts, groups, sharing, statement sources; statement requests | core CLI, user (Hermes chat) |
| Postman | Mailbox setup conversation; scheduled download | core CLI |
| Blacksmith | Scheduled parse; fixes parser plugins when a layout changes | core CLI, repo (code fixes go through a PR) |
| Summarizer | Tags, summaries, assumptions, WhatsApp questions | core CLI, model, WhatsApp, web search |
| Steward | Starts runs, creates kanban cards, watches health, rates stages, reports | kanban, core CLI (metrics), user |
| Kanban | Durable hand-off between agents; one card per stage per run | Hermes dispatcher |
| LM Studio | The only model server; serves one request at a time | all agents |

Profile names reuse the two profiles that already exist (`bank-account-clerk`,
`bank-steward-orchestrator`) and add three with the same prefix.

## 3. How agents run: script first

Routine work must not use the model. Each scheduled stage starts with a **gate script** that runs the
core CLI and decides whether the agent needs to wake up.

```mermaid
flowchart LR
    T["Cron tick"] --> G["Gate script<br/>(runs core CLI)"]
    G -- "ok, nothing new<br/>{wakeAgent:false}" --> Q["Silent. No model call."]
    G -- "ok, work for next stage" --> C["Create next kanban card"]
    G -- "failed / needs judgement<br/>{wakeAgent:true, context}" --> A["Agent wakes with<br/>the failure as context"]
```

| Agent | Normal run | Wakes the model when |
|---|---|---|
| Postman | `hearthledger fetch` | login or network fails; a problem email (failed sender authentication, no PDF, locked zip, matches two accounts, unreadable) |
| Blacksmith | `hearthledger parse` | zero rows, statement doesn't balance, unknown layout |
| Summarizer | `hearthledger tag auto` (rules and history first); `ask compose` sends questions without the model | rows left untagged; a question batch couldn't be sent |
| Steward | `hearthledger health` | any stage failed or rated poorly |
| Onboarder | conversation only | user talks to it |

This uses two Hermes features: pre-run scripts with the `wakeAgent` gate, and script-only cron jobs.

## 4. One run, end to end

```mermaid
sequenceDiagram
    autonumber
    participant CR as Cron
    participant ST as Steward
    participant KB as Kanban
    participant PO as Postman
    participant BS as Blacksmith
    participant SU as Summarizer
    participant DB as Ledger core
    participant U as User (WhatsApp)

    CR->>ST: daily tick (gate: hearthledger health)
    ST->>DB: runs start
    ST->>KB: card "fetch" → Postman
    KB->>PO: dispatch
    PO->>DB: hearthledger fetch
    DB-->>PO: 1 new statement
    PO->>KB: done, card "parse" → Blacksmith
    KB->>BS: dispatch
    BS->>DB: hearthledger parse
    DB-->>BS: 64 rows, balanced, 3 transfers linked
    BS->>KB: done, card "tag" → Summarizer
    KB->>SU: dispatch
    SU->>DB: hearthledger pending --limit 25
    SU->>SU: tag + summarise (model)
    SU->>U: 3 questions (one message)
    SU->>DB: apply tags, assumptions
    SU->>KB: done (questions open)
    U-->>SU: answers (later)
    SU->>DB: apply answers
    ST->>DB: runs finish, rate stages
    ST->>U: "Axis Nov: 64 rows, 3 asked, net −18,200"
```

Kanban settings: `kanban.max_in_progress: 1`, so only one agent holds the model at a time. Cards
are linked parent → child, so a stage starts only when the one before it is done.

## 5. Data ownership

| Data | Owner (writes) | Readers |
|---|---|---|
| users, bank_accounts, groups, sharing | Onboarder | all |
| statement sources, statements | Onboarder (sources), Postman (statements) | Blacksmith, Steward |
| transactions, counterparties | Blacksmith | Summarizer, Steward |
| transfer_links | Blacksmith (proposed), Summarizer (confirmed by user) | all |
| tags, summaries, assumptions, questions | Summarizer | all |
| runs, stage_metrics | each stage (own rows), Steward (ratings) | Steward |

Every write goes through the core CLI and records `actor` (agent or user) and time.

## 6. Deployment and trust boundaries

- One Mac. Hermes gateway serves all five profiles. LM Studio serves Qwen 4 (128K context, one
  parallel slot).
- Data: `~/.hearthledger/` (database, statements, `config.local.toml`). Outside every git repo.
- Secrets: macOS keychain. The config holds keychain service names, never values.
- Code: `~/code/hearthledger` and `~/code/hearthledger-agents`, both public on GitHub.

```mermaid
flowchart LR
    subgraph trusted["Trusted: owner's Mac"]
        A["Agents + core"]
        D[("Data + keychain")]
    end
    subgraph semi["Semi-trusted: user-approved"]
        WA["WhatsApp group"]
        MAIL["Mailbox"]
    end
    subgraph public["Public"]
        GH["GitHub repos<br/>(code + docs only)"]
        WEB["Web search<br/>(merchant names only)"]
    end
    A <--> D
    A <--> WA
    MAIL --> A
    A --> GH
    A --> WEB
```

Rules at the boundaries:
- To WhatsApp: only the rows being asked about, with the account masked.
- To web search: merchant name only. No amounts, dates or account data.
- To GitHub: code and docs only. Enforced by the gitleaks hook, CI and push protection.
- Agents that edit code (Blacksmith fixing a parser) work on a branch and open a PR. They never
  push to `main`.

## 7. Open decisions

| # | Decision | Options | Leaning |
|---|---|---|---|
| D1 | Statement trigger | e-statement subscription, SMS request, WhatsApp, Account Aggregator, netbanking automation | monthly subscription + official SMS request (Axis first); see [research](research/statement-trigger.md) |
| D2 | WhatsApp number | dedicated bot number (recommended by Hermes docs, lower ban risk) vs owner's number | dedicated |
| D3 | Run schedule | daily vs on statement arrival (Postman polls mail, Steward reacts) | daily, revisit after Phase 4 |
| D4 | Python tooling | **decided (Phase 2):** ledger core is standard-library only, Python ≥ 3.11; locally a venv at `~/.hearthledger/venv` on Hermes's bundled Python 3.14 | done |

## 8. Phases

| Phase | Delivers | Repo |
|---|---|---|
| 0 | Repos, leak guardrails | both |
| 1 | These docs | hearthledger |
| 2 | Ledger core: schema, migrations, CLI, tests, import of existing data (local only) | hearthledger |
| 3 | Blacksmith: Axis parser plugin, dedupe, transfer linking | both |
| 4 | Postman | both |
| 5 | Summarizer + WhatsApp | both |
| 6 | Onboarder + statement trigger | both |
| 7 | Steward: orchestration, metrics, ratings | both |
