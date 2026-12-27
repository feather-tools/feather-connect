## 1. First-time setup: only what this change adds

- [x] 1.1 `acceptance-tests/`: steps for the new scenarios in `erp_steps.py`, `pos_steps.py` and `simulator_steps.py`, and what the page objects need: starting the simulator with an ERP 1 hub address and reading why it refused to start; adding a product with any key through the control API; following an entity's link; reading one product or price alone; giving every failure scenario of a system one share in one step

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 erp-simulator "An address with a port that is not a number stops the simulator"
- [x] 2.2 erp-simulator "The link to FG#100 leads back to the Frothing jug"
- [x] 2.3 simulator "The Coffee grinder's price changed a moment ago is not found alone"
- [x] 2.4 erp-simulator "With no product left, prices are still deleted"
- [x] 2.5 pos-simulator "Saving the failure scenarios again leaves the new access token working"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 Item 1, the hub address (`erp/webhook.py`): a port that is not a number or is out of range, and a host `urlsplit` cannot read (such as an unclosed `[`), refused as `SettingsError`; the message names the setting and never the address
- [x] 3.2 Item 2, a number key sent unchanged (`state.py`): `change` compares the key sent and the route's key as text; extend `test_the_key_may_be_given_unchanged` with a number key; a different number still refused
- [x] 3.3 Item 3, links (`erp/odata.py`): each key value in `__metadata.uri` (entities and document items) percent-encoded inside its quotes; the read of one entry needs no extra decoding (the server already decodes the path); a key with `#`, a space, `/`, `%` and a quote
- [x] 3.4 Item 4, a posting whole (design 5, `erp/postings.py`, `state.py`): `SystemState.changes()` public in the kit; the document and its items in one transaction; a write failing half way leaves neither in the state file
- [x] 3.5 Item 5, one entry and the data faults (design 2): `SystemState.served_one(kind, key)`; ERP 1's read of one entity and POS 1's `one_invoice` use it; late rows 404, field added and field removed on one entity, duplicates not
- [x] 3.6 Item 6, automatic mode (design 4, `automatic.py`): `Refusal` from a maker skips that kind's adds, and its changes, this round; its deletes go on; nothing logged
- [x] 3.7 Item 7, the POS expiry (design 3, `state.py`, `pos/tokens.py`): a switch-on count per scenario; one scenario set on counts every time; every scenario set at once counts only off to on; `ExpirySwitch` compares counts
- [x] 3.8 Item 8, deletions kept (design 1, `system.py`, `state.py`): `serves_deletions` on `SimulatedSystem`, off for ERP 1 and POS 1; off keeps none and drops a loaded state file's; on keeps the newest `MAX_ENTRIES` per kind, oldest dropped from memory and file; the kit's test system turns it on
- [x] 3.9 Item 9, Windows (`tests/test_command.py`): the shutdown path of `packages/fcon-cli/tests/test_server_command.py` in place of `send_signal(SIGINT)`
- [x] 3.10 Docs: `simulator/README.md` (`serves_deletions` for a plug-in's author; `changes()` in the kit)
- [x] 3.11 Simulator checks clean from `simulator/`: pytest at 100% coverage, ruff, pyright, vulture, deptry
- [x] 3.12 `openspec validate simulator-fixes --type change`: no errors

## 4. Finish

- [x] 4.1 Review videos recorded and watched by the owner (accepted by the owner, 26-Dec-2026)
- [x] 4.2 Code review (Codex or another Claude model), findings triaged, at most three rounds
- [x] 4.3 PR body lists what was deliberately not handled
- [x] 4.4 Specs synced and the change archived, as the branch's last commit
