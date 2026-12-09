# ADR 0002: Script-first agents, kanban hand-off

- Status: proposed
- Date: 2026-12-09

## Context
The first prototype ran the whole pipeline as one agent prompt. Downloading and parsing worked, but
runs failed when the model was overloaded: one request was rejected as too large and one timed out
after 74 minutes. Only one model is loaded and it serves one request at a time.

## Options
| Option | For | Against |
|---|---|---|
| One agent does everything | simple | long context, fragile, one failure stops all |
| Five agents, all model-driven | clear roles | five agents queue for one model slot; wasted calls on routine work |
| **Five agents, script first** | routine work costs no model time; agents wake only for judgement or failures | gate scripts to maintain |

## Decision
- Deterministic work (fetch, parse, dedupe, link, health) lives in the ledger core CLI.
- Each scheduled stage starts with a gate script; it prints `{"wakeAgent": false}` when nothing needs
  judgement (Hermes skips the model), or wakes the agent with the failure as context.
- Agents hand off through linked Hermes kanban cards with `kanban.max_in_progress: 1`.

## Consequences
- Most daily runs use the model only in the Summarizer.
- Agents never write to the database directly; everything goes through the CLI and is audited.
- Agents that fix code (Blacksmith) do it on a branch and open a PR.
