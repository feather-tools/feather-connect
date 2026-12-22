# 0047. SAP S/4HANA is reached through one CPI pass-through iFlow, its data model kept in the connector

- Status: accepted (the owner, 22-Dec-2026)
- Date: 2026-12-22
- Decision-makers: the project owner
- Decided in: issue #124 (`openspec/changes/connector-sap-s4-cpi`)

## Context and Problem Statement

The first flow reads products and prices from SAP S/4HANA (#124, #125) and later writes sales
orders and goods movements into it (#154). A customer's S/4HANA is rarely reachable from outside
its network: calls go through its SAP Integration Suite, Cloud Integration (CPI), which holds the
Cloud Connector route, the SAP technical users and the audit trail the SAP team trusts. Something
has to sit between the hub and SAP, and someone has to know SAP's data model: which APIs, which
entities and fields, how they page and change. The owner's design paper (15-Dec-2026) and the
owner's change of 22-Dec-2026 settled it for this connector; this record keeps it for the
connectors that follow.

## Considered Options

- One pass-through iFlow, shipped with the connector package as source, with two entry points
  (`/http/fcon/read`, CPI role `fcon.read`; `/http/fcon/write`, role `fcon.write`), each passing
  only the calls on its allow-list to SAP's standard released APIs unchanged; all SAP data-model
  knowledge in the connector.
- One iFlow per business object (products, prices, sales orders), each mapping SAP's data to a
  shape of the hub's own, built and kept by the customer's CPI team.
- Two pass-through iFlows, one for reads and one for writes, each with its own technical user and
  keys (the owner's first design, 17-Dec-2026).
- Calling S/4HANA directly, without CPI.

## Decision Outcome

Chosen option: "one pass-through iFlow with two entry points". CPI stays a guarded door, not a
translator: it signs callers in, checks the role and the allow-list, adds `sap-client` and its own
technical user, and returns SAP's status, ETag and body unchanged. Every change to what is read or
written is a change to the connector package and its one allow-list file, versioned and tested
with it, and the iFlow changes only when its allow-list does. SAP's standard released APIs come
first (clean core, level A); a custom service only for a gap, and BAPI or IDoc only in a dedicated
iFlow, never through the pass-through.

### Consequences

- Good, because the customer's CPI team imports one archive built from the package and reviews
  one allow-list; nothing SAP-specific is designed twice.
- Good, because a leaked read credential cannot write: CPI refuses its role at `/write`, the read
  allow-list holds only GET calls, and the read side's SAP user has display rights only.
- Good, because the connector can be tested end to end against a simulator that behaves like the
  iFlow, with no CPI tenant.
- Bad, because the connector must follow SAP's OData quirks (V2 dates, paging, ETags, CSRF for
  writes) itself, and a new SAP release's changes reach the connector, not CPI.
- Bad, because the iFlow's version and the package's must match; the self-check reads the iFlow's
  `_info` to say when they don't.

## More Information

Mapping iFlows were rejected: data-model knowledge split between two teams and two release
cycles, and the hub would see a shape SAP's documentation does not describe. Two iFlows were
rejected by the owner on 22-Dec-2026: one source with two entry points keeps the allow-lists side
by side, and CPI's roles give the same separation; a second client stays possible as an operator
setting (#154). Direct calls were rejected: most customers allow no route into S/4HANA but
through CPI. The details are in the change's `design.md` and issue #124's agreed design.
