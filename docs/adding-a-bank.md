# Adding a bank

No code change is needed for a bank whose statement is a table with a date, a narration, amounts and
a running balance — which is what Indian banks' PDF and e-statements look like.

1. **Save one statement** from the new bank (keep it outside any repo folder).
2. **If it is password-protected**, add the password to the keychain yourself:
   `security add-generic-password -s hearthledger-<bank>-pdf -a hearthledger -w`
   (it prompts; the password never appears on screen or in shell history).
3. **See its layout safely:** `hearthledger statement add FILE --account <id>`, then
   `hearthledger statement layout <statement_id>` prints each table's size and first rows with names
   and numbers masked — enough to read the header names without exposing anything.
4. **Write a profile** at `~/.hearthledger/banks/<bank_id>.toml`. Copy
   `src/hearthledger/banks/axis.toml` and change:
   - `detect.any_text`: a phrase that appears on the bank's statements;
   - `table.columns`: the header names exactly as the statement prints them (case and punctuation
     don't matter);
   - `amount_style`: `split` for separate withdrawal/deposit columns, `signed` for one amount column
     (with an optional Dr/Cr column named `drcr`);
   - `opening_row` / `closing_row`: how the statement labels its opening and closing balances;
   - `password_ref`: `keychain:hearthledger-<bank>-pdf`;
   - `[email]`: `sender_domains` (the domain statement emails come from) and `subject_regex`, so the
     Postman can find them;
   - `[account] regex`: where the statement prints the account number (only its last 4 are used).
5. **Add the bank and account** if they don't exist: `hearthledger account add --bank <bank_id> ...`
   (the five common Indian banks are already seeded).
6. **Try it:** `hearthledger statement add FILE --account <id>` then `hearthledger parse`.
   - `parsed`: done. Every balance matched.
   - `parse_failed`: usually a column name in the profile doesn't match the header. The error says
     what was missing.
   - `unbalanced`: the error names the first row that doesn't add up; usually a wrapped row or a
     column mapped to the wrong field.
7. **If narrations come out with `channel: other`**, add a rule to `src/hearthledger/rails.toml`
   (with a test in `tests/test_rails.py` using made-up names).
8. **Share it:** move the profile into `src/hearthledger/banks/`, add a test in
   `tests/test_statement_parser.py` built from a synthetic table with the same layout (never a real
   statement), and open a PR.
