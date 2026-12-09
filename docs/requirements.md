# Requirements

Status: draft for review (Phase 1)

## 1. Purpose

HearthLedger is a ledger manager for a person and the people they share money with. It turns bank
statements into one clean, deduplicated ledger. Every transaction is tagged and described, and
transfers between accounts and people are recognised, so the ledger answers "where did our money go"
without anyone typing in transactions.

## 2. Users and their money

| ID | Requirement |
|---|---|
| U1 | A **user** has one or more **bank accounts**, possibly at different banks. |
| U2 | A user can create a **group** (a household, flatmates, a trip) and invite other users. |
| U3 | A user can join a group and choose **which of their accounts are shared** into it. Unshared accounts stay private to that user. |
| U4 | A user can be in many groups and share a different set of accounts with each. |
| U5 | Group views (totals, tags, who paid what) only include shared accounts. |
| U6 | A user can leave a group or un-share an account. Their transactions then disappear from the group's views. |

## 3. Pipeline stages

Each stage is run by one agent. Agents keep a persona (SOUL) and memory, but routine work is done by
deterministic scripts (see [HLD](hld.md)).

### Stage 1: Onboard and request statements (Onboarder)
| ID | Requirement |
|---|---|
| S1.1 | Onboard a user in conversation: name, banks, accounts (stored masked), groups and sharing choices. |
| S1.2 | For each account, record how its statements arrive: bank, sender address, cadence, PDF password convention (as a keychain *reference*, never the value). |
| S1.3 | Make sure a statement for the last *N* days reaches the user's email, on a schedule. **How a bot can trigger this is open:** see [research/statement-trigger.md](research/statement-trigger.md). |
| S1.4 | Never type bank passwords or OTPs. Where a bank needs them, ask the user to do that step. |

### Stage 2: Email and download (Postman)
| ID | Requirement |
|---|---|
| S2.1 | Help the user set up read access to their mailbox (app password into the macOS keychain, typed by the user). |
| S2.2 | Find statement emails per bank (sender, subject pattern, date range) and download their attachments (PDF, ZIP). |
| S2.3 | Never download the same statement twice (email id + file hash). Never delete or move emails. |
| S2.4 | Banks are plugins: adding a bank means adding its email rules, not changing the Postman. |

### Stage 3: Parse, transform, dedupe, link (Blacksmith)
| ID | Requirement |
|---|---|
| S3.1 | Parse each statement and extract **everything it holds**: dates, value dates, amounts, balances, narration, cheque/reference numbers, channel (UPI, NEFT, IMPS, RTGS, card, ATM, cheque), counterparty name, UPI handle or account hint, statement period, opening and closing balance. |
| S3.2 | Store into one schema shared by all banks. Banks are parser plugins. |
| S3.3 | **Deduplicate**: the same transaction from overlapping statements, re-downloads or re-runs is stored once. |
| S3.4 | Check each statement: opening balance + sum of rows = closing balance. Reject or flag a statement that doesn't balance. |
| S3.5 | Link **self transfers**: a user's account A → their own account B shows up twice (debit and credit) and must count as one movement, not as spend plus income. |
| S3.6 | Link **user-to-user transfers**: user 2 pays user 1, and both are in the ledger. |
| S3.7 | Link **payments on someone's behalf**: user 1 pays shop A, then user 2 pays user 1 back. The shop spend belongs to user 2 (fully or partly). |
| S3.8 | On a parse failure (new layout, zero rows, imbalance), stop that statement and report it. Never silently skip. |

### Stage 4: Tag, summarise, ask (Summarizer)
| ID | Requirement |
|---|---|
| S4.1 | Pick up unprocessed transactions from the database. |
| S4.2 | Assign **tags** (category) from a controlled vocabulary, using rules, history (same counterparty before), and the local model. |
| S4.3 | Write a short **summary** and **description**, using history, the model, and web search for unknown merchants. |
| S4.4 | Record every **assumption** it makes (what, why, confidence). |
| S4.5 | When a transaction has no history and no usable description, or confidence is low, **ask the user on WhatsApp** (in their group). Batch questions; never one message per row. |
| S4.6 | Write answers back and learn from them (counterparty → tag/summary). |
| S4.7 | Produce a summary of summaries per period (what changed, top spends). |

### Stage 5: Orchestrate and monitor (Steward)
| ID | Requirement |
|---|---|
| S5.1 | Run the stages in order on a schedule, one model job at a time. |
| S5.2 | Check that nothing is breaking: failed stages, stuck cards, statements not arriving, unbalanced statements. |
| S5.3 | Record and analyse **time taken, load and performance** per stage and per run. |
| S5.4 | **Rate** each stage per run (e.g. success, rows handled, questions asked, accuracy of tags as later corrected by users). |
| S5.5 | Report briefly: one line when all is well; the exact action needed when blocked. |
| S5.6 | Keep the design docs (this file, DFD, HLD, LLD) current when the pipeline changes, and commit them to git. |

## 4. Non-functional requirements

| ID | Requirement |
|---|---|
| N1 | **Local first.** Runs on the owner's Mac with a local model (LM Studio). No cloud LLM. |
| N2 | **Privacy.** No bank data leaves the machine, except the WhatsApp questions users agreed to receive. |
| N3 | **Secrets** live in the macOS keychain or a git-ignored profile `.env`. Code and config refer to them by name. See [SECURITY.md](../SECURITY.md). |
| N4 | **Public repos stay clean.** No real data, identifiers or secrets in git, enforced by hooks, CI and GitHub push protection. |
| N5 | **Idempotent.** Every stage can be re-run safely. |
| N6 | **One model slot.** The local model serves one request at a time; the design must queue, not race. |
| N7 | **Auditable.** Every change to a transaction (tag, summary, link) records who or what made it and when. |
| N8 | **Testable** with synthetic fixtures only. |

## 5. Non-goals

- Moving money, paying bills, or any write action at a bank.
- Storing bank netbanking passwords or OTPs anywhere.
- Investment advice or budgeting rules (may come later, not now).
- A web or mobile UI. Interaction is through Hermes chat and WhatsApp.

## 6. Anti-goals (failure even if it "works")

- A ledger that double-counts self transfers as spending and income.
- An agent that guesses silently instead of recording an assumption or asking.
- Any personal or bank data in a public repo or in a cloud service.
- A pipeline that needs the owner to babysit it daily.

## 7. Open questions

| # | Question | Where it's tracked |
|---|---|---|
| Q1 | How does the Onboarder trigger an N-day statement? Proposed: monthly subscription + the bank's official SMS request (Axis), pending a manual test | [research/statement-trigger.md](research/statement-trigger.md) |
| Q2 | Partial on-behalf payments (user 2 repays half): split rule? | [LLD §5.4](lld.md#54-on-behalf-payments) |
| Q3 | WhatsApp: dedicated bot number vs the owner's own number? | [HLD §7](hld.md#7-open-decisions) |
