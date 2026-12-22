"""Which version a retried task runs on (package-switch, design decision 6), as a plain rule.

`version_to_run` keeps a task's version unless the registry holds it no longer installed; then it
refuses, or, when asked, gives the package's switched-on version.
"""

import pytest

from fcon_server.registry.retries import NotInstalledError, TaskVersion, version_to_run


def a_task(*, is_registered: bool = True, is_installed: bool = False, live: str | None = "1.3") -> TaskVersion:
    return TaskVersion("shop-flows", "1.2", is_registered, is_installed, live)


def test_an_installed_version_is_kept():
    assert version_to_run(a_task(is_installed=True), on_switched_on_version=True) is None


def test_a_version_the_registry_does_not_hold_is_kept():
    assert version_to_run(a_task(is_registered=False), on_switched_on_version=False) is None


def test_a_version_no_longer_installed_is_refused_naming_it():
    with pytest.raises(NotInstalledError) as refused:
        version_to_run(a_task(), on_switched_on_version=False)

    assert (refused.value.problem, refused.value.fix) == (
        "shop-flows 1.2 is no longer installed",
        "Run it on the switched-on version (fcon retry <task> --on-switched-on-version), or install shop-flows 1.2 again.",
    )


def test_asked_to_it_runs_on_the_switched_on_version():
    assert version_to_run(a_task(), on_switched_on_version=True) == "1.3"


def test_with_no_version_switched_on_there_is_nowhere_to_run_it():
    with pytest.raises(
        NotInstalledError, match="shop-flows 1.2 is no longer installed, and shop-flows has no switched-on version"
    ):
        version_to_run(a_task(live=None), on_switched_on_version=True)
