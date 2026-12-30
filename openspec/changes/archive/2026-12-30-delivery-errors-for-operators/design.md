## Context

The ledger's operator moves (`delivery.operating`: retry, skip, supersede; `delivery.resending`:
resend, dismiss) are reached today by `fcon data`, as `system:fcon-data` straight on the database,
and partly by the pages: a delivery's Retry requeues its failed deliver task (`api.runs.retry`), and
a route's set-aside records are sent again or dismissed through `delivery.acting`. The API has no
delivery route. Build 3 removes the `fcon data` moves, so every one must first be reachable as a
person or a token, checked and audited.

```mermaid
flowchart LR
    page[Delivery page<br/>Retry / Skip / Supersede] --> svc
    api["API /api/v1/deliveries…<br/>/routes/{route}/set-aside…"] --> svc
    cli[fcon deliveries …] -->|token| api
    svc["delivery.moves<br/>(new: who may, version read, reason)"] --> ops[delivery.operating]
    svc --> runs[api.runs.retry]
    api --> acting[delivery.acting<br/>send again / dismiss] --> res[delivery.resending]
```

## Goals / Non-Goals

**Goals:** Skip and Supersede on the page and in the API; retry, send again and dismiss in the API;
the retrying line; error and refusal reasons on the record page for operators; `fcon deliveries`.

**Non-Goals:** any change to how the ledger moves a delivery; removing `fcon data` (build 3);
replay and reverse in the API (they stay `fcon data` commands until build 3 decides them); email
alerts (#127).

## Decisions

### 1. One service for a delivery's moves, checked at the version read

`delivery.moves` takes the caller, the delivery's id, the row version the page or the API read,
and the reason. It checks the right, locks the delivery, refuses one no longer at that version
("changed by someone else", 409 in the API), and makes the ledger's move. The page and the API both
call it, so the rules live once. Skip and Supersede are a new right, `ACT_ON_DELIVERIES`, for an
operator; Retry keeps `RETRY_TASKS`.

Rejected: calling `operating.skip` from the route handlers, as `fcon data` does. The version check,
the right and the reason would be written twice, once per caller.

### 2. Retry in the API retries the delivery's failed task, as the page does

`POST /deliveries/{id}/retry` names the delivery's row version and requeues its last task, which
must have failed, through `api.runs.retry`: the engine moves the delivery back to waiting with fresh
tries when the task runs. A failed delivery whose task did not fail (one failed by `fcon data
deliver`, which runs no task) is moved to waiting by `operating.retry`, which adds its task.

Rejected: always `operating.retry`. It skips the engine's rule of one open task per delivery when
its failed task is retried later, and the page would then do one thing and the API another.

### 3. Skip, Supersede and Dismiss always need a reason; Retry and Send again where the environment does

Skip and Supersede stop a delivery for good, as Dismiss closes a record: the owner asked for them
"audited with a reason". A missing reason is refused, and the refusal is audited. Retry and Send
again keep today's rule: a reason only in a protected environment.

### 4. "Retrying" is shown, never stored

A delivery is retrying when it is waiting or applying and its last attempt ended `retried`. N is the
tries spent since its last move to waiting (the chargeable attempts the ledger counts), M the
route's `tries` setting, the next try its open deliver task's `not_before`. Nothing is written, and
the state filter still lists the ledger's states.

Rejected: a `retrying` ledger state. A delivery logic change, which the owner ruled out here.

### 5. The API's set-aside routes sit under their route

`/api/v1/routes/{route}/set-aside/{id}/send-again|dismiss`, because `delivery.acting` checks the
record against the route the page read it on (one set aside as it was read belongs to every route
of its dataset). The deliveries' own routes are by id, since a delivery names its route.

## Threats

- **Who may act.** Every new route depends on `api_caller` (a live token) and checks its right
  before reading the body (`_allowed`); the service checks again. A viewer's token is refused, 403,
  audited. The page's forms carry the CSRF token, as every form does.
- **Tenant.** Every query takes the tenant from the caller's context; a delivery or record of
  another tenant is not found (404).
- **Input.** Ids are UUIDs (422 otherwise), the row version a whole number, the reason plain text of
  at most 500 characters without a control character, `by` a UUID; the route's name at most 300
  characters.
- **Personal data.** The API shows what the pages show: a slice's personal part is hidden from one
  who may not see personal data (`****`); a record's own key is shown to every operator, as the
  route's set-aside page and a delivery's answers show it, and a delivery's values are not in the API.

Checklist (`security-baseline`): authorisation on every route ✓, tenant from context ✓, input
validated ✓, audit of changes and refusals ✓, no secret in answers or logs ✓.

## How it is undone

Nothing is stored that was not before: no migration. Reverting the code removes the forms, routes
and commands; `fcon data` still does every move until build 3.
