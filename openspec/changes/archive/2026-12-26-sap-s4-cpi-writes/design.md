## Context

The SAP S4 CPI connector (#124, ADR 0047) reads through the read entry point of one CPI
pass-through iFlow; its write entry point exists with an empty allow-list. Issue 154's agreed
design (owner, 26-Dec-2026, points 1 to 11) has the hub post each sale as a sales order and a
goods movement through SAP's standard released APIs and that write entry point. The hub sends a
destination a block of changes, each with its `change_id` (the sale's key), the destination ids
the hub keeps from earlier outcomes (`dest_ids`), and `maybe_sent` when an earlier attempt of the
block may have sent it (`fcon_sdk.changes`); a "search first" destination's `find()` is asked
about each maybe-sent change before it is written again (`fcon_sdk.core.sending`).

```mermaid
flowchart LR
  flow["Flow: route transform\nsale -> SAP document"] --> hub["Hub delivery\n(change_id, dest_ids, maybe_sent)"]
  hub --> op["Operations sales_orders,\ngoods_movements (connector)"]
  op -- "GET Fetch / search,\nPOST with token + cookie" --> cpi["CPI iFlow fcon\n/http/fcon/write (role fcon.write)"]
  cpi -- "write technical user" --> sap["SAP S/4HANA\nAPI_SALES_ORDER_SRV\nAPI_MATERIAL_DOCUMENT_SRV"]
```

## Goals / Non-Goals

Goals: the two operations, posted once, refused visibly when SAP refuses or the sale was already
posted, through the write entry point only; the iFlow and ERP 1 able to carry them.

Non-goals: reversing or correcting a posted sale (#216); PATCH, `If-Match`, 412 and `$batch`
(#217); the write side falling back to the read side's client (#218).

## Decisions

### 1. A record is the SAP document in SAP's names; the flow does the mapping

One document is posted per sale (per bill), dated by the sale. A record of `sales_orders` is `A_SalesOrder`'s header fields with its items as
a list under `to_Item`, each item with its pricing conditions under `to_PricingElement`: the
price charged at the till goes in as the condition the flow names, so SAP's price list never
replaces what the customer paid; one of `goods_movements` is `A_MaterialDocumentHeader`'s with `to_MaterialDocumentItem`.
The connector checks only the shape it needs to post: an object, a non-empty list of item objects
(at most 1000), no field the connector sets itself (decision 3); SAP checks the rest and its
refusal refuses the change (decision 5). Rejected: a sale shape of the hub's own that the
connector maps to SAP. Which order type, sales organisation, sold-to party, plant and movement
type a store's sale takes is the customer's set-up, so it belongs in the flow's route transform,
where #125's template shows it; the connector would otherwise grow a setting per field. A return
is a sale of its own to the same operations, with a returns order type and the reverse movement
type (252), and items that hold no stock are left out of the goods movement by the route; neither
needs anything of the connector.

### 2. The security token lives for one block of one operation

`write()` fetches the token once at the block's start (a GET of the operation's entity set with
`$top=0`, `X-CSRF-Token: Fetch`) and keeps it, and the session cookies, in local variables for
that block only; nothing is stored or logged. The cookies are each `Set-Cookie`'s part before
`;`, joined with `; `. SAP's refusal of a token is a 403 with `X-CSRF-Token: Required`: the
connector fetches once more and sends that document once more; a second refusal fails the block
("SAP refused the security token for posting the sales orders, after fetching it again"), so
nothing loops (convention 19). Rejected: a token kept across blocks (it expires with SAP's session,
and a stored cookie would be a secret at rest); a fetch per document (twice the calls, agreed point
3).

### 3. Sent once: the change's id is the document's reference, searched when maybe sent

The connector writes `change_id` into `PurchaseOrderByCustomer` (35 characters) or
`ReferenceDocument` (16, SAP's reference document, where a goods movement keeps the bill it
came from); a longer id, or a record that sets that field, is refused with the reason. These are
the fields SAP's users look a bill up by. `find()` reads the entity set through the write entry point with `$filter=<field> eq
'<id>'` (quotes doubled) and `$top=2`: one found is `applied` with its number, none is not sent,
two fail the block naming both numbers. Rejected: an idempotency key (SAP's OData V2 APIs take
none; `Repeatability-Request-ID` is only in some newer services); a hash of the id (SAP's users
could not find the sale by its number); searching before every post (a GET per document, when
the hub already says which changes may have been sent).

### 3b. From the build: the reference is the sale's key; the token comes with the first post

A change's id is its key and its piece (`INV-000001#0`); SAP's users know the sale by its key. So
the reference holds the key alone for a record that is one piece, and `<key>#<n>` for a later piece
of a record a route split (`INV-000001#1`); the 16 and 35 characters count that text. The token is
fetched just before a block's first post, not at the block's very start: a block whose every
change is refused before SAP is called makes no call at all; it is still one fetch per block of an
operation. The SAP web dispatcher must keep a session on one application server for the token to
be accepted, which it does by SAP's session cookie (README).

### 3c. From the review: a post with no answer is looked for only once SAP is done with it

When CPI gives up on a post (a timeout, a 5xx), SAP may still be posting it; a retry that searched
at once could find nothing and post a second document. So a post with no answer raises `Retry`
with a wait of at least 15 minutes, longer than SAP lets one request run (10 minutes by default);
the token fetch and the search keep the kit's usual waits. Rejected: a uniqueness check in SAP
(the standard APIs have none for these references). When the search finds two documents, the
reason says to remove one in SAP or change its reference, since a reversed goods movement keeps
the original with its reference.

### 4. The destination id is SAP's number; a known one means "posted"

An outcome's `dest_id` is the sales order number, or the material document's `<year>/<number>`
(`2026/4900000001`), its key being both. A change whose `dest_ids` already holds a number for its
`change_id` is refused, upsert or delete alike, naming it ("posted as sales order 1000000001:
change or cancel it in SAP", agreed point 7). A delete of a sale never posted is
`already_current`: SAP holds nothing to remove. Rejected: comparing the record with what SAP holds
(a read per change, and nothing could be done with a difference until #216).

### 5. Who refused decides the change or the block

An answer marked SAP's (`refusals.who_answered`) with status 400, 404, 409 or 422 refuses that
change only, with SAP's message cut to 300 characters, and the block goes on. Every other refusal
fails the block as a read's does: CPI's (its allow-list, its role), SAP's 403 (the write user lacks
a right, which no other change would have), and any other status. 401, 408, 425, 429 and 5xx stay
the kit's (`TokenRejected`, `Retry`). Rejected: refusing each change on any status (an
authorization or allow-list problem would refuse every sale one by one instead of stopping once,
with one reason).

### 6. The kit keeps every `Set-Cookie`

The shared web client builds an answer's headers as a dict, so of several `Set-Cookie` headers only
the last survived, and SAP sends several (its session id and `sap-usercontext`). `WebAnswer` now
joins a header's repeated values with `, `, except `set-cookie`, joined with a line break, since a
cookie's `Expires` holds a comma. Rejected: a multi-valued header map (every package reading
`answer.headers[...]` would change).

### 7. The iFlow 1.1.0: the write entry point passes the token and cookies, as its own SAP user

The write entry point's sender allows `X-CSRF-Token` and `Cookie`; its receiver passes them to SAP
and returns `X-CSRF-Token`, `Set-Cookie`, `ETag` and `Location`; it calls SAP with the new
parameter `S4_WRITE_CREDENTIAL` (default `FCON_S4_WRITE`), the technical user with rights to create
and display sales orders and material documents only. The read entry point is unchanged. The
version goes to 1.1.0, so the self-check sends a customer on a 1.0.0 iFlow to import the new
archive. Rejected: the CSRF fetch inside the iFlow (the owner, 26-Dec-2026).

### 8. The write side's self-check fetches a token

`check_side` on the write side reads `_info` as today, then does decision 2's fetch on each
operation's entity set, which changes nothing; the test's line says the token was fetched. Each
operation declares no `check_write`: the side's check already covers both.

### 9. ERP 1 grows to what the postings need

Its iFlows say 1.1.0 (the old iFlow still 0.9.0). A goods movement takes `ReferenceDocument`
(16); a sales order item takes and serves its pricing conditions (`to_PricingElement`:
`ConditionType`, `ConditionRateValue`, `ConditionCurrency`); a `$filter` on either reference works
through the write iFlow. A failure scenario `csrf-token-expired-once` refuses the next posting's
token and switches itself off. The token fetch sets a session cookie
(`SAP_SESSIONID_ERP1_100`), which ERP 1 does not check, so its existing price changes keep working.
A failure scenario `answer-lost` makes a posted document and then answers 504 as the integration
layer does on a timeout, once per switch-on, so the hub's retry, its `maybe_sent` and `find()` are
tried end to end.

## Threats

- **A leaked write credential** posting arbitrary SAP calls: the write allow-list holds only the
  GET and POST of the two entity sets (inner test on the file and the built archive); the SAP user
  behind `/write` can only create and display those documents (README).
- **A flow's record reaching another API**: the operations take no path from the record; a key in a
  search is quoted with quotes doubled; the record cannot set the reference field.
- **The security token and SAP's session cookies** are secrets for the block's life: kept in local
  variables, never logged, never in a reason or an outcome (inner test on the log lines).
- **SAP's answers** are outside input: JSON parsed strictly, the number taken only from the shape
  decision 4 names; of a refusal only SAP's message, cut to 300 characters, reaches a reason.
- **Endless work** (convention 19): one token refetch per document, two found documents fail the
  block, the kit's retries are the hub's bounded backoff.
- **An older version winning** (convention 20): a posted document is never changed (decision 4).

Checklist (security-baseline): permissions (CPI role `fcon.write`, the write allow-list, the write
SAP user), input (the record's shape, SAP's JSON, sizes), secrets (token and cookies block-local,
client secret worker-only) and limits (1000 items, the kit's timeout) apply; no page, form or
redirect changes.

## Undoing it

Nothing is written to the product's database. A flow that stops routing sales to the operations
posts nothing more; posted documents stay in SAP, as with any posting. The kit's header change only
keeps what was dropped before. A customer staying on the 1.0.0 iFlow keeps the package's earlier
version.
