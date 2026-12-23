"""`fcon budgets` used wrongly: refused by the command line before it calls any server (call-budgets, decision 2).

No server runs: each refusal comes first, so the environment named needs no address.
"""

import json
from collections.abc import Callable

import pytest

type Fcon = Callable[..., tuple[int, str]]


def first_finding(output: str) -> dict[str, str]:
    finding: dict[str, str] = json.loads(output)["findings"][0]
    return finding


@pytest.mark.parametrize(
    "arguments",
    [
        ("set", "shop-api", "--per-day", "0"),
        ("set", "shop-api", "--per-minute", "many"),
        ("set", "shop-api", "--per-hour", "-3"),
        ("set", "shop-api", "--reserved", "95"),
        ("set", "shop-api", "--reserved", "ten"),
        ("unset", "shop-api"),
    ],
    ids=["zero", "words", "below-zero", "reserve-over-90", "reserve-in-words", "unknown-action"],
)
def test_a_wrong_argument_is_refused_before_any_call(fcon: Fcon, arguments: tuple[str, ...]):
    code, output = fcon("budgets", *arguments, "--env", "staging", "--json")

    assert (code, first_finding(output)["code"]) == (2, "usage")


def test_a_set_needs_a_limit(fcon: Fcon):
    code, output = fcon("budgets", "set", "shop-api", "--env", "staging", "--json")

    assert (code, first_finding(output)) == (
        2,
        {
            "level": "error",
            "code": "budget-change-incomplete",
            "where": "fcon budgets set",
            "message": "a set needs the budget's name and at least one limit",
            "fix": "Run: fcon budgets set <name> --per-day <calls> --env staging (or --per-second, --per-minute, "
            "--per-hour, --reserved)",
        },
    )


@pytest.mark.parametrize("action", [("set", "--per-day", "5"), ("clear",)], ids=["set", "clear"])
def test_a_change_needs_the_budgets_name(fcon: Fcon, action: tuple[str, ...]):
    code, output = fcon("budgets", *action, "--env", "staging", "--json")

    assert (code, first_finding(output)["code"]) == (2, "budget-change-incomplete")


@pytest.mark.parametrize("action", [(), ("clear", "shop-api")], ids=["list", "clear"])
def test_only_a_set_takes_limits(fcon: Fcon, action: tuple[str, ...]):
    code, output = fcon("budgets", *action, "--per-day", "5", "--env", "staging", "--json")

    assert (code, first_finding(output)["code"]) == (2, "limits-without-set")
