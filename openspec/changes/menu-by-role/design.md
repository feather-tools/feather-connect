## Context

Every page behind sign-in is drawn inside one shell (`templates/app.html`). On `main` its sidebar
prints one constant, `MENU`: eleven items, the same for every role. So a viewer sees Connections and
is refused when choosing it.

Who may do what is decided in one place (ADR 0016): `users/rights.py`, whose `RIGHTS` table maps
each action to the least role it needs; each role has every right of the roles below it. Deciding
holds also needs a grant (`require_hold_approver`). A page knows the signed-in person's role and
grants through `Who`, and asks `Who.may(action)` whether to show a form.

## Goals / Non-Goals

**Goals:**

- The sidebar shows four groups, each only to the people it is for, as the specs promise.
- The menu never shows a link the server would refuse.

**Non-Goals:**

- No new right or role, and no change to any refusal: the server's checks stay as they are.
- The theme switch at the sidebar's foot (#108a).
- The tabs of the Overview and Administration pages: they stay.

## Decisions

### 1. Each menu item names the action its page needs, and asks the rights table

| Item | Action |
|---|---|
| Overview | "see the overview" |
| Runs, Workers | "see runs" |
| Data | "see stored data" |
| Holds | "decide holds" |
| Flows | "see flows" |
| Routes | "see deliveries" |
| Packages | "see package versions" |
| Connections, Connectors | "see connections" |
| Users | "manage users" |
| API tokens | "manage API tokens" |
| Audit log | "see the audit log" |
| Registry | "manage the package registry" |

An item shows when `Who.may()` allows its action; a group shows when at least one of its items does.
The groups and items are one constant; the template only prints the result. Connectors is the one
item stricter than its page: the owner keeps it out of a viewer's menu (#114, 26-Dec-2026).

*Rejected: the menu keeps its own table of group to least role.* It reads like the issue's table,
but it is a second place deciding who may do what: a right changed in `RIGHTS` and not in the menu
would show a person a link they are refused at, or hide a page they may use. It would also go
against ADR 0016.

### 2. The right to decide holds is read fresh on every request, with the role

`Who.may_decide_holds` is filled from the same user row as the role, on every request.
`Who.may("decide holds")` needs both the role and the grant, the same two checks as
`require_hold_approver`.

*Rejected: remember the grant from sign-in.* A grant taken away or given would not show until the
person signs in again, so the menu would disagree with the server.

### 3. The four Administration items link to the pages' own addresses

Users, API tokens, Audit log and Registry already have an address each (`/users`, `/tokens`,
`/audit`, `/registry`), shown as tabs of one item, "Administration". Each becomes an item that leads
there, and each page, with the pages under it, marks its own item as the current one.

### Where it sits

```mermaid
flowchart LR
    person([Signed-in person]) -->|opens a page| route[Page route]
    route -->|role and grants, fresh| who[Who]
    route --> shell["run_views.shell()"]
    shell -->|"may(action)? per item"| who
    who -->|least role per action| rights[(RIGHTS table<br/>users/rights.py)]
    shell -->|groups and items| template[app.html prints them]
    route -.->|refuses a page as today| rights
```

## Threats

- **A person with less permission opens a page whose item is hidden** by typing its address: the
  server still refuses it and records the refusal, as today (connections spec, "A viewer is refused
  the Connections page"; users-and-access spec, "An operator is refused the users").
- **A person whose role or grant was taken away keeps seeing items**: both are read fresh on
  every request (decision 2).
- **A hidden group leaks what exists**: hidden groups are not in the page at all, not merely
  hidden from view; the roles outline checks the page, not the look.
- Another tenant: the menu holds only fixed links, no tenant data, so nothing crosses tenants.

## Migration Plan

No data change and no setting. Going back is putting the previous version's code back.

## Open Questions

None. No new ADR: the decisions follow ADR 0016.
