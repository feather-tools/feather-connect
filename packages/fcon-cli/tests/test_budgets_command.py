"""Tests of `fcon budgets` against a real server: list the budgets, set and clear their limits (call-budgets, decision 2).

Each test starts the whole server on this machine (`serve`), on the session's database, where the
API works in the tenant `default`, which the tests share: each names a budget of its own. The
command answers as text, or `--json` in the project commands' form; 0 when fine, 2 for a problem a
person fixes.
"""

import json
import re
import secrets
from collections.abc import Callable
from typing import Any

import pytest

from fcon_server.budgets.blocks import Granted, take
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]


@pytest.fixture
def staging(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> Callable[[Role], None]:
    """Starts "staging" and gives a setter of the user's token for it, with the role given."""
    monkeypatch.setenv("FCON_ENV_STAGING_URL", serve())

    def with_token(role: Role) -> None:
        monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(role))

    return with_token


@pytest.fixture
def budget() -> str:
    """A budget's name of the test's own."""
    return f"shop-{secrets.token_hex(4)}"


def as_json(output: str) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads(output)
    return answer


def test_an_operator_sets_a_budgets_limits(fcon: Fcon, staging: Callable[[Role], None], budget: str):
    staging(Role.OPERATOR)

    code, output = fcon(
        "budgets", "set", budget, "--per-second", "10", "--per-day", "100", "--reserved", "30", "--env", "staging"
    )

    assert (code, output) == (0, f"budget {budget}: 10 a second, 100 a day, 30% reserved for high priority.\n")


def test_the_list_shows_each_budgets_limits_and_calls_used(
    fcon: Fcon, staging: Callable[[Role], None], budget: str, store: Store
):
    staging(Role.OPERATOR)
    fcon("budgets", "set", budget, "--per-day", "100", "--env", "staging")
    assert isinstance(take(store, request_tenant(), budget, "normal", want=7, cost=1), Granted)

    code, output = fcon("budgets", "--env", "staging")

    heading, *lines = output.splitlines()
    cells = [re.split(r"\s{2,}", line) for line in lines if line.startswith(f"{budget} ")]
    assert (code, re.split(r"\s{2,}", heading), cells) == (
        0,
        ["BUDGET", "LIMITS", "RESERVED", "USED"],
        [[budget, "100 a day", "0%", "7 today"]],
    )


def test_the_list_in_json_gives_each_budget(fcon: Fcon, staging: Callable[[Role], None], budget: str):
    staging(Role.OPERATOR)
    fcon("budgets", "set", budget, "--per-hour", "40", "--env", "staging")

    code, output = fcon("budgets", "--env", "staging", "--json")

    shown = next(each for each in as_json(output)["budgets"] if each["name"] == budget)
    windows = [(window["length"], window["used"]) for window in shown["windows"]]
    assert (code, shown["per_hour"], windows) == (0, 40, [("hour", 0), ("day", 0)])


def test_an_operator_clears_a_budgets_limits(fcon: Fcon, staging: Callable[[Role], None], budget: str):
    staging(Role.OPERATOR)
    fcon("budgets", "set", budget, "--per-day", "100", "--env", "staging")

    code, output = fcon("budgets", "clear", budget, "--reason", "the shop lifted it", "--env", "staging")

    assert (code, output) == (0, f"budget {budget}: no limit.\n")


def test_a_viewer_may_not_set_limits(fcon: Fcon, staging: Callable[[Role], None], budget: str):
    staging(Role.VIEWER)

    code, output = fcon("budgets", "set", budget, "--per-day", "100", "--env", "staging", "--json")

    assert (code, as_json(output)["findings"][0]["message"]) == (2, "only an operator or above may change budgets")


def test_a_wrong_name_is_refused_by_the_server(fcon: Fcon, staging: Callable[[Role], None]):
    staging(Role.OPERATOR)

    code, output = fcon("budgets", "set", "Shop_API", "--per-day", "100", "--env", "staging", "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "limits-refused")


@pytest.fixture
def production(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The protected environment "production", and an operator's token for it."""
    monkeypatch.setenv("FCON_ENV_PRODUCTION_URL", serve("production", protected=True))
    monkeypatch.setenv("FCON_ENV_PRODUCTION_TOKEN", make_token(Role.OPERATOR))


@pytest.mark.usefixtures("production")
def test_a_protected_environment_needs_a_reason(fcon: Fcon, budget: str):
    code, output = fcon("budgets", "set", budget, "--per-day", "100", "--env", "production", "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "needs-a-reason")
