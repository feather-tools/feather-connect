## Why

An operator can set up connections and watch runs on the dashboard, but every step between
publishing a package and its flows running needs the command line: installing a version, switching
to it, switching its flows on, setting their schedules, and seeing whether a worker runs them. An
operator who uses only the dashboard can't see that a switch is waiting or has failed either
(#161). The owner wants an operator to do the whole journey on the pages (23-Dec-2026, #125).

What people get (#173): a Packages page with each package's state and, on a package's page, its
versions to install and switch to; a Flows page with each flow's switch, schedule and last run,
and a page per flow to change them; a Workers page with who is running what.

## What Changes

- **Packages** (operator and above). One row per package: the switched-on version and its state,
  in the words of `fcon packages` ("switching to 1.3", a failed switch with its last error cut to
  one line, "running a withdrawn version"). A package's page lists its versions, newest first:
  published, installing, installed, refused with what to do, withdrawn, and the one switched on.
- **Install** a published version from the package's page. The page answers at once and refreshes
  itself until the version is installed or refused.
- **Switch** to an installed version, after a page of its own that names the version and each flow
  added, dropped or staying, on or off. A version that fails a switch-on check shows each problem
  there instead, with a link to the connection, flow or package page that fixes it.
- **Cancel** a switch in progress or failed, and **try again** a failed one, on the package's page.
- **Flows** (operator and above). One row per flow: its package and version, on or off, the
  schedule in force and where it came from (code, operator or the product's default), and its last
  run. One press on the row or on the flow's page switches it on or off.
- **A flow's page** lists every setting in force with its source. The schedule, and the time zone
  it is read in, can be changed or cleared back to the code's.
- **Workers** (everyone signed in). One row per worker: running or gone, its code version, the
  package versions it hosts and when it was last heard from; the waiting work by kind; who
  schedules; and a line for each version that waiting work needs and no worker hosts. How a worker
  isolates its package hosts shows to an operator and above only, as now.
- Three items in the menu's plain list (#114 groups it by role).

Every action goes through the service the command line uses, so its right, its audit record and
its refusals are the same. In a protected environment a switch of a package or a flow and a
setting's change ask for a reason first. A form carries the version its page read: a second press
does nothing more, and a change someone else made meanwhile is shown, not overwritten.

Not in this change: publishing, withdrawing and uninstalling from the dashboard; changing a flow's
other settings there; users and tokens pages; the flow picture of R7.2; the menu by role (#114).

How we will know it is broken: each action already writes its audit record and its
`fcon.registry` or audit line, with the request id; the pages add none of their own. Nothing new
to watch, and no new alert.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `package-install`: an operator installs a version from the package's page.
- `package-switch`: the Packages pages: each package's state, its versions, and switching,
  cancelling and trying again from them.
- `catalog-and-settings`: the Flows pages: each flow's switch, schedule and last run, and changing
  them.
- `running-work`: the Workers page.

## Impact

- `fcon_server`: `package_pages.py`, `flow_pages.py`, `worker_pages.py` with their views and
  templates; `registry/package_versions.py` and `registry/switch_preview.py` (what the pages
  read); a row version on a switch, a cancel, a restart and a setting's change; `catalog/flows.py`
  (the list of flows).
- `fcon_cli`: `fcon packages` and `fcon workers` take their words from the services the pages use.
  `fcon switch` to the version a package is already switching to now leaves that switch as it is.
- Data: one migration that only adds an index, for a flow's last run.
- Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`,
  `docs/requirements.md` § 7 (R7.2, R7.7, R7.14).
- Undoing it: the pages can go back out; the index is unused then.
