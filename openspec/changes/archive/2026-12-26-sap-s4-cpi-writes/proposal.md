## Why

A store's sales have to reach SAP S/4HANA, so its stock and its sales figures are right. The SAP
S4 CPI connector reads products and prices (#124) through the one CPI pass-through iFlow (ADR
0047), whose write entry point lets nothing through yet. This change (issue 154) lets a flow post
each sale into SAP the way the owner chose (26-Dec-2026): a sales order and a goods movement,
through SAP's standard released APIs and the iFlow's write entry point. Not POS IDocs, and not
billing without an order.

What people get. A developer routes a sale to two operations of the package, "sales_orders" and
"goods_movements", each record the SAP document in SAP's own field names. Each sale is posted
once, however often a delivery is tried again, and the hub keeps SAP's document number. A sale
SAP refuses, such as one naming a product SAP does not hold, is refused alone with SAP's own
message; the rest of the block is posted. A sale already posted is never changed or deleted by
the hub: a later version, or its delete, is refused naming SAP's number, so the correction is made
in SAP. An operator sets the write side of the connection and tests it: the test checks the
iFlow's write entry point and fetches SAP's security token, changing nothing.

## What Changes

- **Two operations** (agreed point 1): `sales_orders` posts `A_SalesOrder` with its items
  (`to_Item`), `goods_movements` posts `A_MaterialDocumentHeader` with its items
  (`to_MaterialDocumentItem`), each as one body (SAP's deep insert). The record holds the
  document's header fields and its items in SAP's names, each item with the price charged at the
  till as a pricing condition (`to_PricingElement`), so SAP's price list does not replace it; the connector checks its shape first and
  refuses a change whose record it can't post.
- **The write side only** (point 2): every call of a write goes to the iFlow's write entry point
  with the write side's token, the token fetch and the search included.
- **SAP's security token, fetched by the hub** (point 3): once per block of an operation, a GET
  with `X-CSRF-Token: Fetch`; the token and the session cookies are sent with each of the block's
  posts. A token SAP refuses is fetched once more and that post sent once more; refused again, the
  block fails saying so.
- **Sent once** (point 6): the change's id goes into the document's reference
  (`PurchaseOrderByCustomer`, `ReferenceDocument`); when the hub says a change may have
  been sent already, the connector searches SAP by it first, and takes the document found as
  posted. Two documents found fail the block, naming both.
- **A posted document is left to SAP** (point 7): a later version of a posted sale, or its
  delete, is refused, naming SAP's number.
- **Refusals** (point 9): SAP's refusal of one document refuses that change, with SAP's message;
  CPI's refusal fails the block, naming CPI, as a read's does.
- **The iFlow 1.1.0** (point 4): the write entry point passes the security token and the session
  cookies both ways, and SAP's `Location`, and calls SAP as its own technical user, with rights to
  create and display sales orders and material documents only. The write allow-list (point 5):
  the GET and the POST of those two entity sets.
- **Testing the connection** (point 10): on the write side, the iFlow's version and write
  allow-list, then a token fetch.
- **ERP 1** (point 11): its iFlows say 1.1.0; a goods movement takes a reference document; a sales
  order's items keep their pricing conditions; documents are found by their reference through the
  write iFlow; the token fetch sets a session cookie; two failure scenarios act once (an answer lost
  after posting, a security token expiring).

Not in this change: reversing or correcting a posted sale (#216); PATCH with `If-Match`, SAP's
412 and `$batch` (#217); the write side falling back to the read side's client, shown as "same
client" (#218); prices written back.

How we will know it is broken: a post that fails names the connection, the operation and who
refused it (CPI or SAP, with SAP's message), never a token, a cookie, a secret or a record's
values; each block logs its correlation id, which the iFlow keeps with the CPI message, and each
change refused or found already posted is the delivery's own outcome with its reason and SAP's
number. No new metric or alert; `docs/runbook.md` gets entries for a refused security token, a
sale refused by SAP, a sale already posted that changed, and two documents found for one sale.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `sap-s4-cpi-connector`: a developer posts sales into SAP S/4HANA as sales orders and goods
  movements through the iFlow's write entry point; the connection's test checks the write side;
  the iFlow archive lets the postings through.
- `erp-simulator`: ERP 1's iFlows are version 1.1.0; a goods movement takes a reference document;
  a sales order's items keep their prices; documents are found by their reference; the security
  token comes with a session; an answer lost after posting and a token expiring once.

## Impact

- Code: the package `packages/connectors/fcon-connector-sap-s4-cpi` (two operations, the write
  client with the token fetch, the search, the self-check's write side, the allow-list file, the
  iFlow source and its parameters); the ERP 1 module of `simulator/`.
- Data: nothing in the product's database.
- Tests: the package's inner tests against ERP 1 served in process; new acceptance scenarios on
  ERP 1.
- Docs: the package's README (the operations, the CPI setup of the write user and role
  `fcon.write`), `docs/runbook.md`, `docs/requirements.md` § 7 (R13.8, R13.20, R13.21).
- Undoing it: the product's database is unchanged; a flow that stops routing to the operations
  posts nothing more; a customer keeps the 1.0.0 iFlow for reads by staying on the package's
  earlier version.
