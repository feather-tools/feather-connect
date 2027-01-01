# Routes and deliveries

## Route

A **route** is one destination a dataset is sent to. A flow can have several, such as the orders sent
to a warehouse and to the accounts service. Each moves, fails and recovers by itself.

A route can shape what it sends, with a function in the flow's code: change a record, leave it out, or
split it into pieces, such as one line per item of an order. The record the hub keeps stays as it was;
only what that route sends changes.

## Delivery

A **delivery** is one version of a slice on its way to one route. The hub keeps every delivery in its
ledger: its state, each try, the records sent, and what the destination answered for each.

- **In order.** A slice's versions go to a route one after another.
- **Tried again.** A delivery that fails for a passing reason is tried again by itself, with longer and
  longer waits. One that keeps failing stops, and the dashboard says what to do.
- **Takes effect once.** A try can be cut off after the destination took the records and before it
  said so. The connector makes sending them again harmless, each in the way its system allows, such as
  writing by key.

## Set aside

When a destination refuses one record, such as an order with no customer, that record is **set
aside** with the reason, and the rest of the delivery goes on. An operator sends it again once the
cause is fixed, or dismisses it.

## Waiting for a person

Some changes wait for a person's approval before they are sent. A mass delete does unless the flow or
an operator says otherwise, and a flow can name others. What waits is a **hold**. How a flow says it:
[Approval in a flow](../../../project-commands.md#approval-in-a-flow). How an approver decides:
[Holds](../../../server-commands.md#holds-what-waits-for-approval).

When a delivery fails: [Failed deliveries](../../../runbook.md#failed-deliveries) in the runbook.
