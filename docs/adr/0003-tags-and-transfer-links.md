# ADR 0003: Tags for categories, a link table for transfers

- Status: proposed
- Date: 2026-12-09

## Context
Three cases must not be counted as spend or income:
1. a user's own account A → account B;
2. user 2 paying user 1;
3. user 1 pays shop A and user 2 pays user 1 back, so user 2 really paid shop A.

The idea on the table was to handle these with tags.

## Options
| Option | For | Against |
|---|---|---|
| Tags only (`transfer`, `on-behalf`) | simple, already how categories work | a tag sits on one row; it can't say *which* other row is the other half, or how much of the shop payment was repaid |
| **Tags + `transfer_links` table** | each link names both rows (and the original shop payment), a share amount, confidence and who confirmed it | one more table |
| Double-entry accounting | rigorous | heavy for a household ledger |

## Decision
Keep tags for categories (groceries, rent, ...) and add system tags (`transfer:self`, `transfer:user`,
`on-behalf`) so these rows filter like any other tag. Record the pairing itself in `transfer_links`
(kind, out row, in row, original payment, share, confidence, status). See [LLD §5](../lld.md#5-transfer-linking).

## Consequences
- Totals use the links: linked transfers drop out; on-behalf shares move spend to the person who
  really paid.
- High-confidence self transfers are confirmed automatically; on-behalf links are always confirmed by a
  user.
