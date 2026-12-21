## 0. Before the build

- [x] 0.1 Rebase the branch on main once #58 has merged; ADR 0043 is then on main, and the event-seal and webhook-secret code this change touches is #58's

## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A test connector package that signs in with OAuth2 (a page object, as pages/connector_packages.py makes the till package): the stream "invoices" of POS 1 by refresh token, the stream "prices" of ERP 1 by client details, the operation "prices" of POS 1 for the write side, the connection "shop-pos" or "shop-erp", the scheme `Zoho-oauthtoken` for POS 1; variants for the refusal scenarios (a client secret as a plain setting, another token address)
- [x] 1.2 A stub token address in the suite (support/): gives a new refresh token with each token, answers busy, gives 300-second tokens, refuses the client as unknown, or gives tokens the stub API always turns down; counts its calls
- [x] 1.3 Questions about a side's token for the steps: holds one, its time left, set it to 4 minutes left, how many tokens a simulated system gave (through the simulator's call log)
- [x] 1.4 The acceptance stack sets `FCON_SIGN_IN_ALLOW_HTTP=true` for the server, the workers and local runs, so the simulators' plain http addresses sign in

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 oauth2-sign-in: the catalog shows how "shop-pos" signs in; a client secret kept as a plain setting and a connection's own access token field are refused; a second package signing in to "shop-pos" another way is refused
- [x] 2.2 oauth2-sign-in: two reads on two workers sign in once (POS 1); the test and the next read share one token; the ERP's prices read with one sign-in by client details
- [x] 2.3 connections: the invoices read holds only the access token, masked in the log; the database holds no token in plain
- [x] 2.4 oauth2-sign-in: a token with 4 minutes left is renewed first; a busy token address doesn't stop the read; the replaced refresh token is used next time
- [x] 2.5 oauth2-sign-in: expired tokens don't stop the read or a price delivery, which spend no try and send nothing twice; the read fails again and the side pauses
- [x] 2.6 oauth2-sign-in: a refused refresh token fails the read without calling POS 1; the next try waits 5 minutes; a refused client is named; the audit log shows the failure
- [x] 2.7 oauth2-sign-in: a sixth call waits for the oldest to be 10 minutes old; a 5-minute token is refused
- [x] 2.8 oauth2-sign-in: a plain http token address is refused; the token is never sent to another address
- [x] 2.9 oauth2-sign-in: the connection's page shows each side's sign-in (UI checklist in #88, checked at 1280 px)
- [x] 2.10 oauth2-sign-in: a new client secret ends the failed sign-in and keeps the system's refresh token; a new token address clears the secrets; the same refresh token on the write side is refused
- [x] 2.11 oauth2-sign-in: a local run reads the invoices, never given the sign-in's secrets
- [x] 2.12 connections: both sides signing in with one client id are warned about

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The kit: `OAuth2` and `ConnectorPackage(sign_in=)`, checked at construction; `access_token` reserved; the catalog definition carries the declaration and marks the sign-in fields (design 1)
- [x] 3.2 The catalog: the declaration checked again at record; two packages declaring one connection's sign-in differently refused (design 1)
- [x] 3.3 The migration (only adds): `fcon.connection_token` with its unique keys and the partial unique index on `refresh_hash`; `fcon.connection_secret.addresses_fingerprint`; `fcon.task.sign_in_rerun_used`; `fcon.delivery_attempt.is_chargeable` (design 4, 8, 9)
- [x] 3.4 The OAuth2 client: the two grants, client auth in the header or body, https only unless `FCON_SIGN_IN_ALLOW_HTTP`, no redirects, 10 s timeout, 64 KiB cap, passing vs refused, allowlisted codes, short-lived refused with the rotation kept (design 3)
- [x] 3.5 The token service: one-snapshot read with the addresses fingerprint check, create, use, claim with the budget, the fenced write, poll then reschedule without a try, the lost-outcome case, sealing at the `#access`/`#refresh` places, the audit and log line (design 4, 5)
- [x] 3.6 Handing the host: sign-in fields left out, `access_token` added and masked, `Settings.resolve()` not requiring sign-in fields, `sign_in: {scheme, origin}` in the request, for reads, deliveries, event fetches, self-checks and the test kit (design 6)
- [x] 3.7 The kit's signed-in calls: `ctx.http.signed_in`, origin and https checks, cross-origin redirects refused, 401 as `TokenRejected`; `token_rejected` on the wire, refused by the session for a task with no sign-in (design 7)
- [x] 3.8 The rerun: mark stale by token id, requeue without a try, `sign_in_rerun_used`; deliveries' non-chargeable attempts and tries counted apart; event seals hand events back untried; the second rejection fails and pauses (design 8)
- [x] 3.9 Operator edits: generation and clearing on sign-in edits, the rotated refresh token kept unless replaced or the grant changes, the refresh-token hash and its refusal, address changes clearing the secrets, the addresses fingerprint on save (design 9)
- [x] 3.10 Local runs and deliveries sign in in the CLI's process; the self-check signs in through the token service, skips an unset side, warns on one client id (design 10)
- [x] 3.11 The connection's page and `fcon connections show`: the Sign-in line per side (signed in until, failed at with the reason, paused until, not signed in yet)
- [x] 3.12 Docs: `docs/runbook.md` (a failed sign-in, a refused refresh token, a secret saved for another address, getting a Zakya refresh token: self-client consent, the one-time code exchange, scopes, the regional accounts address, a pasted code is not a refresh token); `docs/architecture.md` (the worker calls token addresses); `docs/requirements.md` § 7 (R13.12; R13.20's note that OAuth sides never share a refresh token); ADR 0044 accepted; the new SDK surface noted on #25

## 4. Completion

- [x] 4.1 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated (CI run 50775115159 on the branch; again in the merge queue after the Codex fixes)
- [x] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package, pytest with 100% coverage)
- [x] 4.3 The code review (security) and the adversarial review the owner agreed to, up to 5 rounds, findings triaged; the PR body lists what was deliberately not handled
- [x] 4.4 The owner watches the review videos; then sync the specs and archive the change as the branch's last commit (watched 21-Dec-2026)
