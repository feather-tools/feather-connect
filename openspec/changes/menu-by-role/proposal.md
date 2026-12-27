## Why

Today every signed-in person sees the same plain list of eleven links, whatever their role, and some
of them lead to a page that refuses them. A menu grouped by task (watch, approve, set up, administer)
and showing each person only their groups is shorter and clearer for each person.

## What Changes

- The sidebar's links are grouped under four headings, each shown only to the people it is for
  (R10.2; the owner confirmed this table on #114 on 26-Dec-2026, in place of the issue's own):

  | Group | Items | Who sees it |
  |---|---|---|
  | Monitor | Overview, Runs, Data, Workers | everyone signed in |
  | Approvals | Holds | operator and above with the right to decide holds |
  | Configure | Flows, Routes, Packages, Connections, Connectors | operator and above |
  | Administration | Users, API tokens, Audit log, Registry | administrator |

- The one item "Administration" becomes four, each leading straight to its page. The tabs on those
  pages stay as they are.
- Connectors stays out of a viewer's menu, though its page answers a viewer who opens its address.
- Display only: what each role may do is unchanged, and the server still refuses a page a person
  may not open, even when its address is typed.
- No greyed items: every page the issue planned is built now.
- Not in this change: the theme switch at the sidebar's foot (#108a).

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `dashboard-basics`: every page's menu is grouped, and shows only the groups that are for the person.

## Impact

- The code that builds every page's shell: the menu becomes groups of items, worked out in Python
  from the signed-in person's role and right to decide holds; the shell template only prints them.
- The Administration pages mark their own item in the menu.
- The acceptance suite's page objects for the sidebar.
- `docs/requirements.md` § 7: R10.2 names #114.
- No new dependency, data change or setting.

**How we'd notice it is broken.** Nothing new to watch: the menu only changes what is shown. What
a role may do is still decided by the server, which already logs and records every refused
request (R10.4).
