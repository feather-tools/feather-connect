"""The server reading a load check's answer (package-install, design decision 3; spec: A version that does not load is refused).

The answer comes from package code, so it is untrusted: JSON within 1 MB and a depth of 64, the
definitions of the version being installed, every name under its own package, and no flow
switched on by its code. Pure functions: no database.
"""

import json
from typing import Any

import pytest

from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.registry.load_answers import MOST_DEPTH, read_answer


def answer(**changes: Any) -> bytes:
    """A load check's answer for shop-flows 1.3, with `changes` to its top-level keys."""
    declared = {
        "package": "shop-flows",
        "version": "1.3",
        "flows": [{"name": "shop-flows.orders-sync", "settings": {"schedule": "0 6 * * *"}}],
        "datasets": [],
        "routes": [],
        **changes,
    }
    return json.dumps(declared).encode()


def refused(raw: bytes) -> InstallRefusedError:
    with pytest.raises(InstallRefusedError) as refusal:
        read_answer(raw, "shop-flows", "1.3")
    assert refusal.value.check == "load"
    return refusal.value


def test_the_versions_own_declarations_are_read():
    read = read_answer(answer(), "shop-flows", "1.3")

    assert [each.name for each in read.definitions] == ["shop-flows.orders-sync"]


def test_an_answer_over_a_megabyte_is_refused():
    assert "larger than 1 MB" in refused(answer(padding="x" * 1_000_001)).problem


def test_an_answer_that_is_not_json_is_refused():
    assert "not JSON" in refused(b"Traceback (most recent call last)").problem


def test_an_answer_with_an_integer_too_long_to_read_is_refused():
    assert "not JSON" in refused(b"[" + b"1" * 5000 + b"]").problem


def test_an_answer_that_is_not_utf_8_is_refused():
    assert "not UTF-8" in refused(b"\xff\xfe").problem


def test_an_answer_nested_past_its_depth_is_refused():
    deep: object = "x"
    for _ in range(MOST_DEPTH):
        deep = [deep]

    assert f"nested deeper than {MOST_DEPTH}" in refused(answer(flows=[{"name": "shop-flows.a", "x": deep}])).problem


def test_an_answer_too_deep_for_the_parser_is_refused():
    assert "nested" in refused(b"[" * 100_000 + b"]" * 100_000).problem


def test_an_answer_for_another_package_is_refused():
    problem = refused(answer(package="other-flows", flows=[{"name": "other-flows.a"}])).problem

    assert problem == "the load check answered for other-flows 1.3, not shop-flows 1.3"


def test_an_answer_for_another_version_is_refused():
    assert "not shop-flows 1.3" in refused(answer(version="1.4")).problem


def test_a_name_outside_the_package_is_refused():
    assert "is not a name of shop-flows" in refused(answer(flows=[{"name": "other-flows.orders"}])).problem


def test_a_flow_its_code_switches_on_is_refused():
    switched = answer(flows=[{"name": "shop-flows.orders-sync", "settings": {"on": "on"}}])

    refusal = refused(switched)

    assert refusal.problem == "the code switches the flow shop-flows.orders-sync on; every flow starts switched off"
    assert refusal.fix == "Leave the on setting out of the flow's code: an operator switches a flow on."


def test_a_flow_its_code_leaves_off_is_read():
    off = answer(flows=[{"name": "shop-flows.orders-sync", "settings": {"on": "off"}}])

    assert read_answer(off, "shop-flows", "1.3").package == "shop-flows"


def test_a_wrong_code_value_is_refused():
    assert (
        "shop-flows.orders-sync"
        in refused(answer(flows=[{"name": "shop-flows.orders-sync", "settings": {"tries": "x"}}])).problem
    )


def test_an_answer_the_parser_gives_up_on_as_too_deep_is_refused(monkeypatch: pytest.MonkeyPatch):
    """How deep the parser goes before it gives up depends on the platform's stack."""

    def too_deep(_text: str) -> object:
        raise RecursionError

    monkeypatch.setattr(json, "loads", too_deep)

    assert refused(b"[]").problem == f"its answer is nested deeper than {MOST_DEPTH} levels"
