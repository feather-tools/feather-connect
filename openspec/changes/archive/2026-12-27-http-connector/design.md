## Context

Issue 210's agreed design (owner, 26-Dec-2026, points 1 to 5) says what this change does. This file
holds the technical choices inside it. The kit binds general streams and operations (ADR 0041),
`ctx.http.signed_in` sends an OAuth2 token to a side's address only (ADR 0044), and the server
keeps a side's values as `<side>.<name>`.

```mermaid
flowchart LR
    flow["flow code<br/>path, records, key, pages, repeat"] --> pkg["fcon-connector-http<br/>stream and operation 'records'"]
    op["operator<br/>Connections page, fcon connections"] -- "kind, address, values" --> srv[("the side's settings and<br/>sealed secrets")]
    srv --> worker["worker<br/>OAuth2: signs in (ADR 0044)"]
    worker -- "kind, origin, one secret" --> web["ctx.http.signed_in"]
    pkg --> web -- "https, the side's address only" --> api["the JSON web API"]
```

## Goals / Non-Goals

**Goals:** the package; the choice of sign-in in the kit, the server, the page and the command
line; signed-in calls by key and by user and password.

**Non-Goals:** the engine and delivery code (#206); several triggers on one dataset (#207); many
records in a call; the simulator app (#144's PR is open on it).

## The flow, from start to finish

```python
import fcon_connector_http as http
import fcon_sdk as fc

orders = fc.Dataset(
    "orders",
    http.package.stream(
        "records",
        connection="shop-api",
        path="/orders",
        records="data.orders",
        key="id",
        pages=http.PageNumber("page", size=100),
        changed=http.ChangedSince("updated_since", field="updated_at"),
        one="/orders/{key}",
        deleted=http.Marked("status", "archived"),
    ),
)

prices_to_shop = fc.Route(
    http.package.operation(
        "records",
        connection="shop-api",
        key="sku",
        set=http.Call("PUT", "/prices/{key}"),
        repeat=http.SetById(),
    ),
    name="prices-to-shop",
)
```

What the operator sets for each side: `sign_in` (`none`, `api_key`, `password`,
`client_details`, `refresh_token`), `base_url`, and what the kind needs: `header` and the secret
`api-key`; `user` and the secret `password`; `token_url`, `client_id`, the secret `client-secret`,
`scope`, `client_auth` (`basic` or `body`), and the secret `refresh-token`.

## Decisions

### 1. The choice is a declaration of the package, and the kind a setting of the side

`ConnectorPackage(sign_in=SignInChoice(kind="sign_in", base_url="base_url", kinds={...}))` maps each
option of a `Literal` setting to `NoSignIn()`, `ApiKey(header=, key=)`, `UserPassword(user=,
password=)` or `OAuth2(...)`, whose parts name the connection's fields. The kit checks it when the
package is made, and the server again when it is recorded, as for `OAuth2`. Fields a kind doesn't
use are optional and never asked for. Where the server and the command line read a side's
`OAuth2` today they ask one function for the declaration in force, so the token service is
unchanged. Rejected: a new column for the kind: a migration, and a second way to audit and set a
value.

### 2. The web client sends the secret; the package's code is not given it

A task's `sign_in` gains `kind` and, for a key, the header's name, for a password, the user; its
one secret crosses as `access_token` does, under a reserved name. The sign-in's fields are left out of
the package's settings, as OAuth2's are. The connector always calls `ctx.http.signed_in`, which
for `none` adds nothing and still stays on the side's address. A 401 raises `TokenRejected` for
OAuth2 only; for the other kinds it fails the task, naming what to check. The wire masks the
password and its Basic form. Rejected: the connector building the header: neither the address nor
the masking could be enforced.

### 3. One save, one transaction

The page's form posts to one route that runs the existing setting and secret changes in one
transaction under the side's lock, each with its own version and audit record and the one reason;
a refusal rolls all back. The command line changes one value at a time, as today, and an address
changed there clears the side's secrets, as ADR 0044's edits do. The form posts the version it read of each value. The kinds' fields are all in
the page and CSS shows the chosen kind's, so it works with no script; the server takes only the
chosen kind's. Rejected: a form reloaded for each kind: what was typed would be lost, or sent back
and forth, secrets included.

### 4. A list is read as changes until the hub can ask before it deletes

A stream without `changed=` is declared a change-stamp read that asks for everything each time:
the hub's fingerprints find what changed, and the hub never deletes what such a read doesn't
give. So convention 21 holds with no change to the engine. It offers no `list_all` either, since a
scheduled comparison would delete unasked today. Once #206 is on `main`, a stream with `one=`
becomes `Full()` and gets `list_all`; one without stays as it is. If #206 merges before this change
does, that switch is made here. `fcon check` prints a note the source carries when `one=` is left
out. Rejected: `Full()` now: it deletes unasked, a level 1 finding. Rejected: `Full()` with a cap of
nothing: a cap holds deletes for approval, and an approver could let them through.

### 5. Pages are small objects with one method

`PageNumber`, `Offset`, `CursorIn`, `NextLink` and a plain function all answer "the next request,
or none, given the last request and its answer". One loop calls them, remembers a digest of every
request made, and fails on one seen before; a full page whose keys all came before stops it too,
for an API that ignores its page parameter. A next link must stay on the side's address. Rejected:
a limit on the number of pages alone: it stops late, and cuts a long honest list.

### 6. A repeat's way is an object the flow must give

`SetById()`, `IdempotencyKey(header=)`, `ExternalId(field=)` and `SearchFirst(find=)` each set the
destination's `repeat_safe`, which becomes an instance's as `deletes` did (#121). `repeat` is an
option the general operation needs, so leaving it out is refused at load; the kit's refusal gains
the package's own words for why. `set=` is one call that creates or updates by id, and goes with
`SetById()`; `create=`, with or without `update=`, needs one of the other three. A record goes to
`update=` when the hub knows the API's id for it, else to `create=`. Without `delete=` the
operation's deletes are `skip`. In a path `{key}` is always the hub's key and `{id}` the id the API
gave when it created the record; a change that needs an id nobody knows is set aside, never sent
under another. (Review round 1.) Rejected: an operation
for each way: four names for one thing, and none to refuse.

### 7. A deleted record by its mark

A record with the mark is given as `Deleted(key)` in the block that read it, and by `fetch` too, so
the check #206 adds gets the same answer. A "not found" for one record counts only when the API
finds another record by the same path: a mistyped path would otherwise delete every record an
event names. (Review round 1.)

With an empty list there is no other record, so testing the connection proves the path instead
(the owner, 26-Dec-2026): the self-check is named the flow's datasets that use the connection, and
a source with `check_read`, the kit's read-side twin of `check_write`, reads its list's first
record and asks for it by `one=`. "Not found" fails the test; an empty list is a warning. Rejected:
`fcon check`, which calls no system, and failing an event's delete while the list is empty.

### 8. Tests

The contract tests of the kit run against a stub web API in the package's tests. The acceptance
scenarios use a stub shop in `acceptance-tests/support`, beside the ones for tokens and budgets.
Rejected: a third system in the simulator app: #144's open PR changes the parts it would build on.

## Threats (security-baseline)

- An operator points a side at an address of their own to collect a key: a new address needs the
  secret typed again, and a secret keeps the fingerprint of the address it was saved for, checked
  before any call; tested.
- The other system redirects a signed-in call, or its next link names another host: refused before
  the call; tested.
- A key or password reaches a log, a page or an audit record, or comes back in the API's message:
  masked, its Basic form too; tested with an echoing stub.
- A header's name or a user smuggles a second header: both are checked, no line breaks, a header
  name of the allowed characters; tested.
- An answer too large or too slow: a size limit on each answer and the client's timeout; tested.
- A record's key changes the path (`../admin`): the key is escaped whole in a path; tested.
- A viewer posts the form: the same right as every change to a connection, and the form's token.

Checklist: no new dependency; every change audited with its reason, secrets by name only.

## Undoing it

No migration. The previous version reads the same tables; a connection it doesn't know keeps its
values unused.
