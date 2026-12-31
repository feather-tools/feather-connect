# 0067. The connector kit is a connector's public way into the flow library

- Status: proposed (needs the owner's acceptance)
- Date: 2027-01-01
- Decision-makers: the project owner
- Decided in: issue #209, candidate 4 (the owner, 29-Dec-2026; `openspec/changes/flow-library-tidy`)
- Amends: 0041 (connector packages)

## Context and Problem Statement

A connector package builds on `fcon_sdk.kit` (ADR 0041), but the built-in connectors also import
`fcon_sdk.boundary.web`, `boundary.signing_in`, `boundary.frames` and `core.exact_json`, which are the
package host's and the engine's own code. Nothing said which of these a release may change. Connectors
are moving to a repository of their own (ADR 0063, #243), and the public interface is to be checked
between releases (#25), so a connector author needs to know what is promised.

## Considered Options

- **Public modules in the kit that re-export what connectors use**, promised stable; `boundary`, `core`
  and `engine` stay internal, and an import rule refuses them in a connector's or a template's code.
- **Move that code into the kit**, so the host and the server import it from there.
- **Make `boundary` and `core` public** as they are.

## Decision Outcome

Chosen option: "public modules that re-export". One implementation stays where it is; the kit names
what is promised.

- `fcon_sdk`, `fcon_sdk.kit`, `fcon_sdk.kit.web` (a connector's web client's answers), `kit.exact_json`,
  `kit.signing_in` and `kit.frames` (the frame limits a connector stays inside), `fcon_sdk.testing` and
  the package `fcon_sdk.engine` (the in-memory engine a flow's tests run) are the public interface. A
  name they list in `__all__` keeps its meaning between versions; a removal or an incompatible change
  takes a new major version (semver, the `change-modes` skill).
- `fcon_sdk.boundary` and `core`, and the modules inside `fcon_sdk.engine`, are internal: any release
  may change them.
- The code of every package under `packages/connectors/` and `packages/templates/` imports none of them,
  checked by `tests/test_import_rule.py`; the ready-made integrations' repository runs a copy of that
  test. A connector's own tests may still use internal modules, to drive the package host (#25).

### Consequences

- Good: a connector author knows what a release keeps, and #25 has a list of names to check.
- Good: the host and the server are free to change their own code.
- Bad: a name a connector needs that is still internal has to be added to the kit first.
