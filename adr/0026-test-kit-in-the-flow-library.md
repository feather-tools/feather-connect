# 0026. The test kit ships in the flow library, with pytest as an optional extra

- Status: accepted; [0065](0065-a-flow-runs-only-through-a-hub.md) removes `fcon run`, so only the test kit uses the engine
- Date: 2026-11-30
- Decision-makers: the project owner
- Decided in: issue #51's build (the SDK design, issue #49 point 6: "pytest fixtures")

## Context and Problem Statement

Issue 49 point 6 promises pytest fixtures for a flow's tests: memory sources and destinations, a
recording destination, controlled time and injected faults, plus a connector kit and contract
scenarios. They need the in-memory engine, which lives in the flow library because `fcon run`
uses it too. Fixtures import pytest. A package host installs the flow library for every package,
and pytest has no place there. Where does the kit live, and how does pytest come with it?

## Considered Options

- In the flow library, `fcon_sdk.testing`; only its plugin module imports pytest, which is the
  optional extra `fcon-sdk[testing]`; a project turns the plugin on in its `conftest.py`.
- The same, with pytest a plain dependency of the flow library.
- The same, with the plugin registered as a `pytest11` entry point, loaded by pytest by itself.
- A fourth workspace package, `fcon-testing`.

## Decision Outcome

Chosen option: "in the flow library, pytest an optional extra, turned on in `conftest.py`",
because the kit and the engine are one piece of code a developer installs together, a package
host never carries pytest, and a test run loads the plugin only where a project asks for it.
pytest is real, maintained and already the project's own test runner.

### Consequences

- Good, because a developer gets the engine, the kit and the fixtures from one package.
- Good, because the server's own test runs do not load the kit's fixtures unasked.
- Bad, because a project writes one line (`pytest_plugins = ["fcon_sdk.testing.plugin"]`), which
  `fcon new` (issue 52) writes for it.
- Rejected the entry point: it would load in every pytest run of an environment with the flow
  library, before coverage starts. Rejected a fourth package: ADR 0002's three packages.
