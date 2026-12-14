## Context

The agreed design is issue 87's "Design so far (owner, 7-Dec-2026): connections and secrets",
with the owner's rule of 13-Dec-2026 (code default, operator override, Clear, the value in force
and its source). #105 built the service: `connections.viewing` (list, show, each value's source
and version) and `connections.changing` (set, clear, set a secret; reason, version check, audit,
log). #86 built the shell: one plain sidebar, light theme, Reload, the busy script. This change
adds only routes, views and templates.

```mermaid
flowchart LR
    browser --> routes["connection_pages<br/>GET and POST routes"]
    routes --> views["connection_views<br/>what each page shows"]
    routes --> svc["connections.viewing / changing<br/>(#105)"]
    cli["fcon connections"] --> svc
    svc --> store[("connection_setting,<br/>connection_secret,<br/>connection_test, audit")]
```

## Goals / Non-Goals

**Goals:** the list page and the connection page; Edit, Clear, Set/Replace a secret with a reason
and the version read; refusals shown on the page; no secret's value in any answer.

**Non-Goals:** Test connection on the page and the run actions (waiting for the owner, issue 87
questions 1 to 6); the menu by role and dark theme (#108).

## Decisions

### 1. Forms post to the connection's page; the answer renders the page

Each form posts to `/connections/<name>/settings/<setting>` (`action=set` or `clear`) or
`/connections/<name>/secrets/<secret>`, with the form token, the reason and `version`, the row
version the page read. Success redirects (303, relative, convention 5) to the connection's page
with `?changed=<name>`, which shows a one-line notice. A refusal renders the page with status 409
(changed since read) or 400 (any other refusal) and the refusal's own text, the service's
message, beside the form. No JavaScript is needed: #86's busy script only stops a second send.

- Rejected: HTMX partial swaps. A full page answer is simpler and needs no new script.

### 2. Edit opens in place by address, not by script

Each setting row has an Edit link to `?edit=<setting>` (and Set or Replace to `?secret=<name>`),
which renders that row as a form: a text field (a password field for a secret, never filled), a
reason and Save, with Cancel back to the page. Clear is a small form of its own with a reason.
Keyboard-only use and scripts-off both work.

### 3. Rights: the service decides

The routes call the service, which requires `SEE_CONNECTIONS` or `CHANGE_CONNECTIONS` (operator).
`NotAllowedError` answers 403 with the refused page, as for any right; an unknown connection 404.
The sidebar shows Connections to everyone until #108 hides items by role.

### 4. The source as the owner's rule says

`code`; `operator: user:<id>, <when>` (the store's `updated_by`, the time in the shell's format);
`not set`. Secrets: `Set`, with the same who and when, or `Not set`.

## Risks / Trade-offs

- A secret is typed in a browser: the form posts over the same HTTPS and form token as sign-in,
  the field has `autocomplete="new-password"`, and the answer never echoes it, also on refusal.
- Undo: no data change; removing the routes removes the feature.
