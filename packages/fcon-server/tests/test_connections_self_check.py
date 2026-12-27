"""A connector package's self-check as the server keeps and shows it (connector-packages, design decision 5)."""

import pytest

from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.connections.self_check import (
    SHARED_CREDENTIALS,
    as_json,
    from_json,
    line_text,
    shared_credentials,
    summary,
)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        (CheckLine("side", "read", "ok"), "read side: ok, signed in"),
        (CheckLine("stream", "invoices", "ok"), "stream invoices: ok, read one block"),
        (CheckLine("operation", "prices", "ok"), "operation prices: ok, checked without writing"),
        (CheckLine("dataset", "orders", "ok"), "dataset orders: ok, read as its flow reads it"),
        (CheckLine("dataset", "orders", "warning", "the list is empty"), "dataset orders: warning, the list is empty"),
        (CheckLine("side", "write", "not_configured"), "write side: not configured"),
        (
            CheckLine("operation", "stock", "not_tried", "it can't be checked without writing"),
            "operation stock: not tried, it can't be checked without writing",
        ),
        (
            CheckLine("side", "read", "failed", "the till refused the key"),
            "read side: failed, the till refused the key",
        ),
        (SHARED_CREDENTIALS, "warning: writes are not separated from reads: both sides use the same credentials"),
    ],
    ids=[
        "side",
        "stream",
        "operation",
        "dataset",
        "a datasets warning",
        "not configured",
        "not tried",
        "failed",
        "warning",
    ],
)
def test_each_line_is_said_in_words(line: CheckLine, text: str):
    assert line_text(line) == text


@pytest.mark.parametrize(
    ("read", "write", "shared"),
    [
        ({"api-key": "k3y"}, {"api-key": "k3y"}, True),
        ({"api-key": "k3y"}, {"api-key": "other"}, False),
        ({"api-key": "k3y"}, {}, False),
        ({}, {}, False),
    ],
    ids=["the same key", "two keys", "one side", "no secret"],
)
def test_sides_share_credentials_only_when_every_secret_is_the_same(
    read: dict[str, str], write: dict[str, str], shared: bool
):
    assert shared_credentials(read, write) is shared


def test_lines_are_kept_and_read_back_as_they_were():
    lines = (CheckLine("side", "read", "ok"), SHARED_CREDENTIALS)

    assert from_json(as_json(lines)) == lines


def test_a_test_without_lines_keeps_none():
    assert as_json(()) is None


@pytest.mark.parametrize(
    "stored", [None, {"part": "side"}, [{"part": "side", "name": "read", "outcome": "later"}], ["ok"]]
)
def test_what_this_version_cannot_read_gives_no_line(stored: object):
    assert from_json(stored) == ()


def test_the_summary_names_each_lines_outcome_without_its_reason():
    lines = [CheckLine("side", "read", "failed", "the till refused k3y"), CheckLine("stream", "invoices", "not_tried")]

    assert summary(lines) == "read side failed, stream invoices not_tried"


def test_the_summary_of_no_line_says_so():
    assert summary([]) == "no line"
