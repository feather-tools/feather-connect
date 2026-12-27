## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The SAP project sets the write side with ERP 1's addresses only, with its own client, or at another token address; the connection's page objects read a setting's source, a secret's state and its note, the write side's Sign-in line, and clear a secret (pages/sap_project.py, pages/connection_pages.py, pages/connection_commands.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 sap-s4-cpi-connector: the sale posted with the read side's client; the page shows the write side's client id and secret as the read side's
- [x] 2.2 sap-s4-cpi-connector: clearing the write side's own client on the page brings back the read side's
- [x] 2.3 sap-s4-cpi-connector: the write side's Sign-in line says "same client as the read side"
- [x] 2.4 sap-s4-cpi-connector: one client, two tokens, ERP 1 signing the program in twice
- [x] 2.5 sap-s4-cpi-connector: a write side at another token address fails before any call; its secret shows not set
- [x] 2.6 sap-s4-cpi-connector: a new read side secret shows the write side not signed in yet
- [x] 2.7 connections: one client by the package's choice draws no warning

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The kit: `OAuth2(write_uses_read_client=...)`, kept in the catalog only when true, read back by `from_json` (design 1)
- [x] 3.2 The worker's snapshot: the write side's unset client id and secret from the read side, the secret only for the same addresses, the fingerprint of the versions used (design 2)
- [x] 3.3 A read side client edit starts the write side afresh (design 3)
- [x] 3.4 `changing.clear_secret`, the page's Clear on the write side's client secret, `fcon connections clear-secret` (design 4)
- [x] 3.5 The page and `fcon connections show`: source "read side", "the read side's", "the read side's is for other addresses", "same client as the read side"
- [x] 3.6 The self-check: no "writes are not separated" warning for a package that declares the fallback
- [x] 3.7 The SAP S4 CPI package declares the fallback; its version goes up; README "Limits" and set-up
- [x] 3.8 Docs: `docs/runbook.md` (the warning entry, "sign-in failed"), `docs/requirements.md` § 7 (R13.8, R13.20)

## 4. Completion

- [x] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps; CI runs the full suite
- [x] 4.2 Every end-of-change check of the Python column passes for the files the change touches
- [x] 4.3 The verifier's checklist on #218 passes at 1280 px; one Codex review, its findings triaged; the PR body lists what was deliberately not handled
- [x] 4.4 Review videos to the Demos folder; sync the specs and archive the change as the branch's last commit
