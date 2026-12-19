# 0040. The simulator is one package in a uv project apart from the product, its simulated systems modules found by entry point

- Status: accepted by the owner, 19-Dec-2026
- Date: 2026-12-17, changed 2026-12-18 for the owner's one-package wording of R13.21 (number 0038 was taken on main by the inbox)
- Decision-makers: the project owner (accepted on PR #142, 19-Dec-2026)
- Decided in: issue #131 (the simulator app), with #132 and #133 building on it

## Context and Problem Statement

R13.21 asks for a simulator app, "one package apart from the product (`fcon-simulator`)", that
runs simulated systems side by side, "every simulated system a module of that package, released
with it" (owner, 18-Dec-2026), and that never runs in production. The product is one uv workspace
(`packages/*`, one lock file) and one image built from it. Where does the package live, and how
does the app find a simulated system?

## Considered Options

- A uv project of its own under `simulator/`, with its own lock file, holding the one package
  `fcon-simulator`: the app, the kit, and each simulated system as a module
  (`fcon_simulator.erp`, ERP 1, and `fcon_simulator.pos`, POS 1), each listed by
  the package itself in the entry point group `fcon_simulator.systems`.
- The same project, with a package per simulated system (`fcon-simulator-<system>`), as this ADR
  first proposed on 17-Dec-2026.
- A member of the product's workspace under `packages/`.
- Systems listed by import path in a setting.

## Decision Outcome

Chosen option: "one package in a uv project of its own, systems found by entry point", because
the owner's R13.21 makes the simulator one package released as one, so there is one version to
keep current and one install for a test environment; and because a uv project of its own keeps
the simulator out of the product's lock file, its checks and its image, as the acceptance suite is
kept out, so adding or changing a simulated system never touches the product. The package lists
its own systems as entry points, so the app has no list of systems in its code: adding a system is
a module and one line in the package's `pyproject.toml`. The project reuses the product's tool
settings (ruff extends the root's) and the same checks.

### Consequences

- Good, because the product's `uv sync --locked`, image and checks are unchanged.
- Good, because a connector's own tests can depend on `fcon-simulator` and mount one system in
  process (`SimulatedSystem.app()`), so the simulator and the connector's tests use one code base.
- Good, because the app, the kit and every system share one version and one release.
- Bad, because a connector's tests install every simulated system, not only the one it needs; the
  package has no dependency beyond the app's own, so this costs little.
- Bad, because CI runs a second project: one more job, one more lock file to keep current.
- Bad, because the simulator copies the product's colour tokens and error style instead of
  importing them; they can drift apart, which only changes how a test tool looks.
- Rejected: a package per system (the owner's R13.21 now says one package); a member under
  `packages/` (the product's lock file and the image build would change with every simulator);
  import paths in a setting (a setting to keep in every test environment, and a typo found only at
  start).
