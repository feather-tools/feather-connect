"""A connector package's self-check through a package host, from the supervisor's side (connector-packages, design decision 5).

The supervisor sends one `check` frame with both sides' values; the host answers `end`, ok or
failed, with a line per side, stream and operation. Each line is checked and masked again here.
The host's own side is tested in fcon_sdk's test_host_connector_packages.py; here a scripted
host answers.
"""

import logging
from dataclasses import replace

import pytest
from server_kit import ScriptedHost

from fcon_sdk.boundary.self_check import CheckLine, SideValues
from fcon_server.hosting.session import ConnectionTestEnding, SelfCheckRequest, run_self_check

READ_KEY = "r34d-k3y-0f-the-till"
WRITE_KEY = "wr1te-k3y-0f-the-till"

REQUEST = SelfCheckRequest(
    "shop-flows",
    1,
    "fcon-connector-till",
    "shop-till",
    {
        "read": SideValues({"environment": {"address": "https://till.example.test"}}, {"api-key": READ_KEY}),
        "write": SideValues({}, {"api-key": WRITE_KEY}),
    },
)

READ_OK = {"part": "side", "name": "read", "outcome": "ok", "reason": None}


def answered(*lines: object, outcome: str = "ok", **more: object) -> ScriptedHost:
    return ScriptedHost(({"type": "end", "outcome": outcome, "lines": list(lines), **more}, b""))


def test_the_check_frame_carries_both_sides_values():
    host = answered(READ_OK)

    run_self_check(host, REQUEST)

    (told,) = host.told()
    assert (told.type, told.header["connector_package"], told.header["sides"]) == (
        "check",
        "fcon-connector-till",
        {
            "read": {
                "settings": {"environment": {"address": "https://till.example.test"}},
                "secrets": {"api-key": READ_KEY},
            },
            "write": {"settings": {}, "secrets": {"api-key": WRITE_KEY}},
        },
    )


def test_the_check_frame_names_the_flows_modules_and_its_datasets_that_use_the_connection():
    host = answered(READ_OK)

    run_self_check(host, replace(REQUEST, modules=("shop_flows",), datasets=("orders",)))

    (told,) = host.told()
    assert (told.header["modules"], told.header["datasets"]) == (["shop_flows"], ["orders"])


def test_a_datasets_line_may_be_a_warning():
    line = {"part": "dataset", "name": "orders", "outcome": "warning", "reason": "the list is empty"}

    ending = run_self_check(answered(READ_OK, line), REQUEST)

    assert ending.lines[1] == CheckLine("dataset", "orders", "warning", "the list is empty")


def test_the_check_gives_the_hosts_lines():
    ending = run_self_check(
        answered(READ_OK, {"part": "stream", "name": "invoices", "outcome": "not_configured"}), REQUEST
    )

    assert ending == ConnectionTestEnding(
        "ok", None, (CheckLine("side", "read", "ok"), CheckLine("stream", "invoices", "not_configured"))
    )


def test_a_lines_reason_is_masked_of_both_sides_secrets():
    line = {"part": "side", "name": "write", "outcome": "failed", "reason": f"refused {WRITE_KEY} after {READ_KEY}"}

    ending = run_self_check(answered(line, outcome="failed", reason="write side: refused"), REQUEST)

    assert ending.lines == (CheckLine("side", "write", "failed", "refused **** after ****"),)


@pytest.mark.parametrize(
    "line",
    [
        {"part": "warning", "name": "shared", "outcome": "warning"},
        {"part": "side", "name": "read", "outcome": "fine"},
        {"part": "side", "name": "read", "outcome": "warning"},
        {"part": "side", "name": "", "outcome": "ok"},
        {"part": "side", "name": "read", "outcome": "ok", "reason": 7},
        "read side ok",
        {"part": ["side"], "name": "read", "outcome": "ok"},
        {"part": "side", "name": "read", "outcome": {"ok": True}},
    ],
    ids=[
        "a warning",
        "an outcome",
        "a warning of a side",
        "no name",
        "a reason not a text",
        "not an object",
        "a part list",
        "an outcome object",
    ],
)
def test_a_line_the_host_cannot_give_breaks_the_protocol(line: object):
    host = answered(line)

    ending = run_self_check(host, REQUEST)

    assert (ending.outcome, str(ending.reason).startswith("the package host broke the protocol")) == ("failed", True)
    assert host.stopped_for == "protocol"


@pytest.mark.parametrize("field", ["part", "outcome"])
def test_a_line_the_host_cannot_give_is_not_repeated_in_the_reason(field: str):
    # Repeating it would escape a secret holding a backslash, past the redactor that masks it as given.
    key = "k3y\\with-a-backslash"
    request = replace(REQUEST, sides={"read": SideValues({}, {"api-key": key})})
    host = answered({**READ_OK, field: [key]})

    ending = run_self_check(host, request)

    assert "backslash" not in str(ending.reason)


def test_lines_that_are_not_a_list_break_the_protocol():
    ending = run_self_check(ScriptedHost(({"type": "end", "outcome": "ok", "lines": "all ok"}, b"")), REQUEST)

    assert ending.reason == "the package host broke the protocol: a self-check gives a list of at most 500 lines"


def test_a_check_cannot_end_as_a_connector_without_a_test():
    ending = run_self_check(answered(outcome="no_test"), REQUEST)

    assert ending.reason == "the package host broke the protocol: a check cannot end no_test"


def test_a_host_that_says_it_crashed_failed_the_check_with_no_line():
    ending = run_self_check(ScriptedHost(({"type": "crash"}, b"")), REQUEST)

    assert ending == ConnectionTestEnding("failed", "the package host ended without an answer (exited)")


def test_the_lines_logs_are_logged_masked(caplog: pytest.LogCaptureFixture):
    host = ScriptedHost(
        ({"type": "log", "level": "INFO", "message": f"signing in with {READ_KEY}"}, b""),
        ({"type": "end", "outcome": "ok", "lines": [READ_OK]}, b""),
    )

    with caplog.at_level(logging.INFO, logger="fcon.hosting"):
        run_self_check(host, REQUEST)

    assert caplog.messages == ["self-check of shop-till: signing in with ****"]


def test_a_sides_secrets_are_never_printed():
    assert READ_KEY not in repr(REQUEST)
