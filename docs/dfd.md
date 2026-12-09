# Data flow diagrams

Status: draft for review (Phase 1). Notation: rounded boxes are processes, cylinders are data stores,
rectangles are external entities. Dotted lines are control or alerts, not data.

## Level 0: context

```mermaid
flowchart LR
    U["User / group members"]
    B["Banks"]
    M["Mailbox<br/>(IMAP)"]
    W["WhatsApp"]
    WEB["Web search"]
    HL(("HearthLedger"))

    U -- "onboarding answers,<br/>account sharing choices" --> HL
    HL -- "requests to trigger a statement<br/>(when a human step is needed)" --> U
    B -- "statement e-mails<br/>(password-protected PDF)" --> M
    HL -- "statement request<br/>(method: see research)" --> B
    M -- "statement attachments" --> HL
    HL -- "batched questions,<br/>period summaries" --> W
    W -- "answers" --> HL
    HL -- "merchant lookups<br/>(names only, no amounts)" --> WEB
    WEB -- "merchant info" --> HL
```

What crosses the machine boundary:

| Flow | Leaves the Mac? | Contains |
|---|---|---|
| Mailbox → HearthLedger | inbound | statement emails |
| HearthLedger → WhatsApp | **yes** | question text: date, amount, short narration of the rows being asked about |
| HearthLedger → Web search | **yes** | merchant name only |
| Everything else | no | |

## Level 1: pipeline

```mermaid
flowchart TB
    U["User"]
    B["Banks"]
    M["Mailbox"]
    W["WhatsApp"]

    P1(["1. Onboarder<br/>onboard + request statements"])
    P2(["2. Postman<br/>find + download statements"])
    P3(["3. Blacksmith<br/>parse, dedupe, link transfers"])
    P4(["4. Summarizer<br/>tag, summarise, ask"])
    P5(["5. Steward<br/>orchestrate + monitor"])

    D1[("D1 Ledger DB<br/>users, accounts, groups,<br/>transactions, links, tags")]
    D2[("D2 Statement store<br/>~/.hearthledger/statements")]
    D3[("D3 Keychain<br/>secrets by name")]
    D4[("D4 Kanban<br/>task cards")]
    D5[("D5 Run log<br/>runs + metrics")]

    U -- "profile, accounts,<br/>sharing choices" --> P1
    P1 -- "users, accounts, groups,<br/>statement sources" --> D1
    P1 -- "statement request" --> B
    B -- "statement e-mails" --> M

    D1 -- "statement sources<br/>(sender, subject, cadence)" --> P2
    D3 -- "mailbox app password" --> P2
    M -- "attachments" --> P2
    P2 -- "PDF files" --> D2
    P2 -- "statement records<br/>(status=received)" --> D1

    D2 -- "PDF files" --> P3
    D3 -- "PDF password" --> P3
    P3 -- "transactions, counterparties,<br/>transfer links, status=parsed" --> D1

    D1 -- "untagged transactions,<br/>history" --> P4
    P4 -- "tags, summaries,<br/>assumptions" --> D1
    P4 -- "questions" --> W
    W -- "answers" --> P4

    P5 -. "cards: run stage N" .-> D4
    D4 -. "next ready card" .-> P2
    D4 -. "next ready card" .-> P3
    D4 -. "next ready card" .-> P4
    P2 -- "stage metrics" --> D5
    P3 -- "stage metrics" --> D5
    P4 -- "stage metrics" --> D5
    D5 -- "metrics" --> P5
    P5 -. "one-line report / alert" .-> U
```

## Level 2: Blacksmith (stage 3)

The stage with the most logic, broken down.

```mermaid
flowchart LR
    D2[("Statement store")]
    D3[("Keychain")]
    D1[("Ledger DB")]

    A(["3.1 Open PDF<br/>(decrypt with password ref)"])
    B(["3.2 Detect bank + layout<br/>pick parser plugin"])
    C(["3.3 Extract rows + header<br/>(period, opening/closing)"])
    V(["3.4 Validate<br/>opening + Σ rows = closing"])
    N(["3.5 Normalise<br/>ISO dates, paise, channel,<br/>reference, counterparty"])
    K(["3.6 Dedupe<br/>dedupe_key"])
    L(["3.7 Link transfers<br/>self, user-to-user, on-behalf"])
    F(["Fail: flag statement,<br/>wake agent"])

    D2 --> A
    D3 --> A
    A --> B --> C --> V
    V -- "balanced" --> N --> K --> D1
    V -- "not balanced / 0 rows" --> F
    D1 -- "candidate rows<br/>(same amount, ±2 days)" --> L
    L -- "transfer_links" --> D1
```
