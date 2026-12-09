# Research: how the Onboarder gets an N-day statement sent

Status: research done 2026-12-09, decision proposed (needs a manual test per bank). Web research
only; nothing here has been tried against a real account yet.

## Question
Requirement S1.3: make a statement for the last *N* days reach the user's email, on a schedule,
without the bot ever typing a bank password or OTP.

## Options found

### A. Automatic e-statement subscription (all banks, monthly)
| Bank | What exists | Source |
|---|---|---|
| Axis | Free; registering an email enables it. Savings: monthly. Current accounts: monthly, weekly or daily. | [Axis e-statements](https://www.axis.bank.in/bank-smart/e-statements) |
| HDFC | Netbanking → Accounts → Manage e-Statement, monthly | [HDFC blog](https://www.hdfc.bank.in/blogs/digital-banking/view-download-account-statement-hdfc-bank-app) |
| ICICI | Monthly email in months with transactions | [ICICI terms](https://www.icici.bank.in/terms-condition/account-statement-by-email) |
| Kotak | On request, same working day; no subscription page found | [Kotak help](https://www.kotak.bank.in/en/help-center/bank-account/delivery-checkbook-statements/how-frequently-do-you-send-a-statement-.html) |

One-time setup by the user, then nothing per statement. Limitation: fixed (usually monthly) periods.

### B. On-demand request by SMS from the registered mobile (no login, no OTP)
| Bank | Command (per the source) | Confidence | Source |
|---|---|---|---|
| Axis | `ESTMT <last 5 digits of account> <dd-mm-yyyy> <dd-mm-yyyy>` to 56161600 → PDF for that range to the registered email | **official page** | [Axis e-statements](https://www.axis.bank.in/bank-smart/e-statements) |
| SBI | one-time `REG <account>`, then `ESTMT <account> <4-digit code>` → last 6 months, locked with the code; destination number differs between sources | official page, number unclear | [SBI quick banking](https://sbi.co.in/portal/web/services/sbi-quick-missed-call-banking) |
| Kotak | `STMT <last 4 digits>` → last 3 months | third-party only | [Kotak SMS banking](https://www.kotak.bank.in/en/digital-banking/ways-to-bank/sms-banking.html) |
| HDFC, ICICI | no confirmed full-statement SMS command | — | — |

This is the only option found that gives **any date range on demand with no login**. The Mac can
send the SMS through Messages with iPhone Text Message Forwarding (AppleScript). The user is
sending their own request from their own number, which is how the bank intends it to be used. Not yet
tested against a bank short code.

### C. WhatsApp banking
Axis, HDFC and Kotak have WhatsApp banking menus with statement options. Exact flows are
unconfirmed, and driving WhatsApp from software means an unofficial client or UI scripting. Treat it
as a manual fallback only.

### D. Account Aggregator (RBI framework)
**Not available to a hobby app.** Data users (FIUs) must be regulated entities (RBI, SEBI, IRDAI or
PFRDA) ([Sahamati](https://sahamati.org.in/financial-information-user-fiu),
[RBI directions](https://rbi.org.in/Scripts/BS_ViewMasDirections.aspx?id=12936)). Sandboxes (Setu,
Finvu) serve mock data only. A consumer app (Fold) exports AA data as CSV for a fee, but that puts
the data with a third party, which conflicts with requirement N2.

### E. Netbanking browser automation
Every login needs an OTP and sometimes a CAPTCHA, and automated access likely breaks netbanking
terms. Bypassing either is off the table. Rejected.

## Proposed decision
1. **Baseline for every bank:** the user turns on the monthly e-statement subscription once
   (Onboarder walks them through it).
2. **Axis (first bank):** for N-day statements, the Onboarder sends the official `ESTMT` SMS from the
   user's own number through macOS Messages. The Postman then picks up the email as usual.
3. **SBI, Kotak:** same SMS approach once a manual test confirms the command and number.
4. **HDFC, ICICI:** monthly subscription only; for an N-day statement, the Onboarder asks the user to
   request one in netbanking (about a minute).
5. **Never:** browser automation of netbanking, Account Aggregator through third parties.

## Before Phase 6 (manual checks with the user)
- [ ] Send one Axis `ESTMT` SMS by hand: does the PDF arrive? How long does it take? What is the max range?
- [ ] Send the same SMS from the Mac through Messages: does it reach the short code?
- [ ] Note the PDF password convention from the covering email and store it as a keychain entry.

## Privacy notes
- The SMS contains only the last 5 digits of the account number and dates.
- The full account number is never stored; the Onboarder asks for the last 5 digits when it needs to build
  an Axis SMS and keeps them in the keychain, not in the database.
- PDF password conventions are stored as keychain entries per bank and account, never in config or git.
