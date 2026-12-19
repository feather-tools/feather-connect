## Context

Every page behind sign-in is drawn inside one shell (`templates/app.html`). Its sidebar prints a
list of items that `run_views.shell()` builds from one constant, `MENU`: Overview, Runs and
Connections, the same for every role. So today a viewer sees Connections and is refused when
choosing it.

Who may do what is decided in one place (ADR 0016): `users/rights.py`, whose `RIGHTS` table maps
each action to the least role it needs; each role has every right of the roles below it. Deciding
holds also needs the approver grant (`require_hold_approver`). A page already knows the signed-in
person's role through `Who`, and asks `Who.may(action)` whether to show a form; `Who` does not
know the approver grant yet.

## Goals / Non-Goals

**Goals:**

- The sidebar shows five groups, each only to the people it is for, as the specs promise.
- An item not built yet shows when it is expected and leads nowhere.
- The menu can never disagree with what the server lets a person open.

**Non-Goals:**

- No new right or role, and no change to any refusal: the server's checks stay as they are.
- The theme switch at the sidebar's foot (#108a).
- Pages for the planned items (Deliveries, Holds, Flows, Datasets, Users, Tokens).

## Decisions

### 1. Each menu item names the action its page needs, and asks the rights table

Each item names the action of `RIGHTS` its page needs: Overview "see the overview", Runs and
Deliveries "see runs", Connections "see connections", Flows and Datasets "record the catalog",
Users "manage users", Tokens "manage API tokens", Holds "decide holds". An item shows when
`Who.may()` allows that action; a group shows when at least one of its items does. The groups,
their items and each planned item's expected release are one constant beside today's `MENU`; the
template only prints the result.

*Rejected: the menu keeps its own table of group to least role.* It reads like the issue's table,
but it is a second place deciding who may do what: a right changed in `RIGHTS` and not in the menu
would show a person a link they are refused at, or hide a page they may use. It would also go
against ADR 0016.

*Trade-off:* a planned item points at the nearest existing action (Flows and Datasets at "record
the catalog", a developer's). The change that builds the page sets its real action.

### 2. The approver grant is read fresh on every request, with the role

`Who` gains whether the signed-in person has the approver grant, filled where the role is filled,
from the same user row, on every request. `Who.may("decide holds")` then needs the role and the
grant, the same two checks as `require_hold_approver`.

*Rejected: remember the grant from sign-in.* A grant taken away or given would not show until the
person signs in again, so the menu would disagree with the server, and it would work unlike the
role, which is read fresh.

### Where it sits

```mermaid
flowchart LR
    person([Signed-in person]) -->|opens a page| route[Page route]
    route -->|role and approver grant, fresh| who[Who]
    route --> shell["run_views.shell()"]
    shell -->|"may(action)? per item"| who
    who -->|least role per action| rights[(RIGHTS table<br/>users/rights.py)]
    shell -->|groups and items| template[app.html prints them]
    route -.->|refuses a page as today| rights
```

## Threats

- **A person with less permission opens a page whose item is hidden** by typing its address: the
  server still refuses it and records the refusal, as today (connections spec, "A viewer is
  refused the Connections page"). The menu reads the same `RIGHTS` table, so it cannot show a page
  the server refuses; the roles outline in the specs proves what each role sees.
- **A person whose role or grant was taken away keeps seeing items**: both are read fresh on
  every request (decision 2); an inner test builds `Who` after the grant is removed.
- **A planned item is used to reach an unbuilt page**: it has no address, so there is nothing to
  follow; the spec's "Flows show they are coming in a later release" proves it.
- **A hidden group leaks what exists**: hidden groups are not in the page at all, not merely
  hidden from view; the roles outline checks the page, not the look.
- Another tenant: the menu holds only fixed links, no tenant data, so nothing crosses tenants.

## Risks / Trade-offs

- [A planned item's stand-in action differs from the one its page will need] → the change that
  builds the page sets the real action; the specs' roles outline catches a wrong group.
- [Greyed text can be hard to read] → the acceptance suite's automatic accessibility check runs
  on the shell in light and dark (dashboard-basics, "Accessible in light and dark").

## Migration Plan

No data change and no setting. Going back is putting the previous version's code back.

## Open Questions

None. No new ADR: both decisions follow ADR 0016.
