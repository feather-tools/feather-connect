## 1. First-time setup — `acceptance-tests/` exists; nothing to add before the first step

## 2. Step definitions — one task per pending step; each = fails for the right reason → implement → passes → commit

- [x] 2.1 oauth2-sign-in: Given the read side's client secret of "shop-pos" is not set, and an operator has opened the form to set it
- [x] 2.2 oauth2-sign-in: And another operator has changed the read side's token address
- [x] 2.3 oauth2-sign-in: When the first operator saves the client secret, with a reason
- [x] 2.4 oauth2-sign-in: Then the page says the addresses of the read side were changed by someone else, and to check them and enter the secret again (designs 1, 3 and 4)
- [x] 2.4.1 (added) inner: a secret entered for addresses changed since is refused, and nothing is stored
- [x] 2.4.2 (added) inner: the page's form carries the addresses' fingerprint, and its save names it
- [x] 2.5 oauth2-sign-in: And the page shows the new token address
- [x] 2.6 oauth2-sign-in: And the read side's client secret stays not set

## 3. What the scenario does not show — each is an inner test

- [x] 3.1 A changed base address is refused too
- [x] 3.2 A secret removed by the address change and entered again is refused, though its version matches
- [x] 3.3 A secret set when the form opened and removed by the address change is refused naming the addresses, not the secret (design 4)
- [x] 3.4 A post without the fingerprint is refused for a sign-in secret, and nothing is stored (design 2)
- [x] 3.5 A secret of no sign-in, and the command line, are saved as before: the tests there before pass unchanged (test_connection_pages.py, fcon-cli test_connections_command.py)
- [x] 3.6 A form opened again after another refusal keeps the fingerprint it was first opened with (design 4)
- [x] 3.7 The refusal answers 409, and is logged and audited with the secret's name, never its value

## 4. Completion

- [ ] 4.1 Run the change's scenario by name: it passes, with no pending or undefined step; the merge queue runs the full suite
- [ ] 4.2 Every end-of-change check of the Python column passes for the files the change touches
- [ ] 4.3 Docs: `docs/requirements.md` § 7 (R13.12: #159), and `docs/runbook.md` if an entry becomes untrue
- [ ] 4.4 One local review, its findings triaged; a separate verifier checks the message on the real page at 1280 px or wider
- [ ] 4.5 Sync the specs and archive the change as the branch's last commit; no review video (owner's rule: only for new features), said in the PR body
