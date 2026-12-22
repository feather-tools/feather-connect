"""Python's order of package versions, and trial versions (package-install, design decision 6; PEP 440).

An install without a version takes the newest that is not a trial version unless trial versions
are asked for. Pure functions: no database.
"""

import pytest

from fcon_server.registry.version_order import is_trial, newest

ASCENDING = [
    "1.0.dev1",
    "1.0a1",
    "1.0a2.dev1",
    "1.0a2",
    "1.0b1",
    "1.0rc1",
    "1.0",
    "1.0.post1.dev1",
    "1.0.post1",
    "1.1",
    "1.3",
    "1.10",
    "1!0.1",
]


@pytest.mark.parametrize("index", range(len(ASCENDING) - 1))
def test_each_version_is_newer_than_the_one_before(index: int):
    older, newer = ASCENDING[index], ASCENDING[index + 1]

    assert newest([newer, older], trial=True) == newer
    assert newest([older, newer], trial=True) == newer


def test_trailing_zeros_make_the_same_release():
    assert newest(["1.3", "1.3.0"], trial=False) in ("1.3", "1.3.0")
    assert newest(["1.3.0", "1.2.9"], trial=False) == "1.3.0"


@pytest.mark.parametrize(("version", "trial"), [("1.4rc1", True), ("1.4.dev2", True), ("1.4a1", True),
                                                 ("1.4", False), ("1.4.post1", False)])  # fmt: skip
def test_a_trial_version_has_a_pre_release_or_development_part(version: str, trial: bool):
    assert is_trial(version) is trial


def test_trial_versions_are_left_out_unless_asked_for():
    assert newest(["1.3", "1.4rc1"], trial=False) == "1.3"
    assert newest(["1.3", "1.4rc1"], trial=True) == "1.4rc1"


def test_with_no_version_to_choose_from_there_is_none():
    assert newest(["1.4rc1"], trial=False) is None
    assert newest([], trial=True) is None


def test_a_version_python_does_not_accept_is_never_chosen():
    assert newest(["1.3", "not-a-version"], trial=True) == "1.3"
