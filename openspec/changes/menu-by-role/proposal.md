## Why

Today every signed-in person sees the same plain list of links, whatever their role, and nothing
hints at what's coming. A menu grouped by task (watch, approve, set up, build, manage) and showing
each person only their groups is shorter and clearer for each person, and greyed items show what's
planned without the menu needing reshaping later.

## What Changes

- The sidebar's links are grouped under five headings, each shown only to the people it is for
  (R10.2, the design agreed in #86 and split into #114):

  | Group | Items | Who sees it |
  |---|---|---|
  | Monitor | Overview, Runs, Deliveries (M1.1, greyed) | everyone signed in |
  | Approvals | Holds (#111, greyed) | users with the approver grant |
  | Configure | Connections | operator and above |
  | Build | Flows, Datasets (M1.1, greyed) | developer and above |
  | Admin | Users, Tokens (later, greyed) | administrator |

- An item that isn't built yet shows its milestone, greyed, and goes nowhere when clicked.
- Display only: what each role may do is unchanged, and the server still refuses a page a person
  may not open, even when its address is typed.
- Not in this change: the theme switch at the sidebar's foot (#108a).

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `dashboard-basics`: every page's menu shows only the groups the person's role allows, and items
  not built yet are greyed with their milestone.
- `connections`: says plainly that a developer, like an operator and an administrator, may open the
  Connections pages, as the server already allows (the menu shows them to a developer).

## Impact

- The code that builds every page's shell: the menu becomes groups of items, worked out in Python
  from the signed-in person's role and approver grant; the shell template only prints them.
- The shell template and the stylesheet: group headings and greyed items.
- The acceptance suite's page objects for the sidebar.
- `docs/requirements.md` § 7: R10.2 names #114.
- No new dependency, data change or setting.

**How we'd notice it is broken.** Nothing new to watch: the menu only changes what is shown. What
a role may do is still decided by the server, which already logs and records every refused
request (R10.4).
