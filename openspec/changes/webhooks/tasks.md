## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The events project page object gains: orders sent by the shop's webhook (`Events(secret=Secret("shop_webhook"), signature="hmac-sha256")`, its source naming the connection "shop-orders"); orders whose source can `list_all()` from the fake shop system, with a schedule; an orders source that says the day is closed (in full, or through noon)
- [x] 1.2 A page object for the shop's webhook: signs a body with a secret (or another, or none) and posts it to the hub, keeping the answer; and the operator setting the webhook's secret with `fcon connections set-secret`

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 webhooks: a signed event is kept at once and delivered; sent twice, taken once
- [x] 2.2 webhooks: another secret or none is refused, nothing kept; a secret not set refuses and is logged; a dataset without a webhook secret refuses
- [x] 2.3 webhooks: a request over 1 MiB is refused; an event the hub cannot take refuses the whole request, naming it
- [x] 2.4 connections: the webhook's secret counts among its connection's secrets
- [x] 2.5 events-and-readiness: a source closing the day starts the report; closed through noon leaves it waiting
- [x] 2.6 events-and-readiness: the scheduled comparison of a pushed dataset delivers a lost order and deletes one no longer listed

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 SDK: `Events` refuses an unknown scheme (`unknown-signature`); the catalog refuses a webhook secret on a source with no connection (`webhook-without-connection`); `Block(closed_through=...)` takes an aware datetime only
- [x] 3.2 The migration: `fcon.dataset_closure`, and its table description in the store
- [x] 3.3 The receiver's edge cases unit-tested: `Content-Length` over the cap, a chunked body over it, a signature without `sha256=`, a body that is not JSON after a good signature, an unopenable secret
- [x] 3.4 `fcon data push` reads through `fcon_server.events.envelope`, its answers unchanged
- [x] 3.5 From the adversarial review: a webhook secret is never given to a host once its dataset is retired or the secret renamed; two datasets sharing a connection's webhook secret are refused (`shared-webhook-secret`), in the SDK and when recording, across packages; a signed webhook with another site's `Origin` is taken

## 4. Reconcile

- [ ] 4.1 The end-of-change checks (ruff, pyright, vulture, deptry per package, pytest 100%), the acceptance features changed (`-i`)
- [x] 4.2 Docs: `docs/architecture.md` (the receiver), `docs/runbook.md` ("webhooks refused"), `docs/requirements.md` § 7 (R3.2, R3.19, R5.2, R10.6, R13.3)
- [ ] 4.3 The events-and-readiness Purpose loses "Until the hub receives webhooks itself, a developer sends events from the command line" when the specs are synced
