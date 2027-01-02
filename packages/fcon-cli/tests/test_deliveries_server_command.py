"""Tests of `fcon deliveries` against a real server (#209, point 12b and build 3b).

Each test starts the whole server on this machine (`serve`), on the session's database, where the
API works in the tenant `default`; tokens and routes are each test's own. A move reads the row
version first and acts at it, with the reason given; the audit log names the token.
"""

import json
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from delivery_kit import answer, fail, try_again
from server_kit import Ledger, a_catalog, an_order

from fcon_cli import server_deliveries
from fcon_server.delivery import browsing, listing, operating, recording
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-deliveries-command")
type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]
ENV = ("--env", "staging")


@pytest.fixture
def staging(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> Callable[[Role], None]:
    """Starts "staging" and gives a setter of the user's token for it, with the role given."""
    monkeypatch.setenv("FCON_ENV_STAGING_URL", serve())

    def with_token(role: Role) -> None:
        monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(role))

    return with_token


@pytest.fixture
def erp(store: Store) -> Ledger:
    """A route of a dataset by day of its own, in the tenant `default`."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {}})
    return Ledger(store, DEFAULT, dataset_id, routes["erp"])


def name_of(route: Ledger) -> str:
    return route.run(lambda tx: listing.route_name(tx, route.route_id))


def failed(route: Ledger, day: str = "2026-10-18") -> UUID:
    delivery_id = route.seal(an_order(1001, day=day))
    fail(route, delivery_id, "no answer")
    return delivery_id


def as_json(output: str) -> dict[str, Any]:
    return json.loads(output)


def test_a_routes_deliveries_are_listed_with_why(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    first = failed(erp)
    retried = erp.seal(an_order(1002, day="2026-10-19"))
    try_again(erp, retried, "timed out")
    waiting = erp.seal(an_order(1003, day="2026-10-20"))

    code, output = fcon("deliveries", "list", name_of(erp), *ENV)

    assert code == 0, output
    [line] = [each for each in output.splitlines() if str(waiting) in each]
    following = output.splitlines()[output.splitlines().index(line) + 1]
    assert not following.startswith(" "), following  # nothing to say of it: no indented reason follows
    assert str(first) in output and "  no answer" in output
    assert "  retrying: try 1 of 6, last error: timed out, next try at " in output


def test_a_list_narrowed_to_a_state_and_answered_as_json(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    first = failed(erp)
    erp.seal(an_order(1002, day="2026-10-19"))

    code, output = fcon("deliveries", "list", name_of(erp), "--state", "failed", *ENV, "--json")

    assert (code, [each["id"] for each in as_json(output)["deliveries"]]) == (0, [str(first)])


def test_an_empty_list_says_so(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)

    assert fcon("deliveries", "list", name_of(erp), *ENV) == (0, "no deliveries.\n")
    assert fcon("deliveries", "set-aside", name_of(erp), *ENV) == (0, "no records set aside.\n")


def test_a_delivery_is_shown_with_what_may_supersede_it(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    first = failed(erp)
    later = erp.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    code, output = fcon("deliveries", "show", str(first), *ENV)

    assert code == 0, output
    assert f"delivery {first} of 18 Oct 2026, version 1 to {name_of(erp)}" in output
    assert "  failed: no answer" in output and f"may be superseded by {later} (waiting)" in output


def test_a_skip_names_its_catch_up_and_the_token(
    fcon: Fcon, staging: Callable[[Role], None], erp: Ledger, database_url: str
):
    staging(Role.OPERATOR)
    delivery_id = failed(erp)

    code, output = fcon("deliveries", "skip", str(delivery_id), "--reason", "sent by hand", *ENV)

    assert code == 0, output
    assert output.startswith(f"delivery {delivery_id} is skipped; catch-up ")
    with psycopg.connect(database_url) as connection:
        [(by,)] = connection.execute(  # the skip's own row: the setup's moves before it have no reason
            "SELECT created_by FROM fcon.audit WHERE row_key = %s AND action = 'update' AND reason = 'sent by hand'",
            [str(delivery_id)],
        ).fetchall()
    assert str(by).startswith("token:"), by


def test_a_retry_and_a_supersede(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    retried, first = failed(erp, "2026-10-17"), failed(erp)
    later = erp.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])

    again = fcon("deliveries", "retry", str(retried), *ENV)
    superseded = fcon("deliveries", "supersede", str(first), "--by", str(later), "--reason", "full read", *ENV)

    assert again == (0, f"delivery {retried} is to be tried again.\n")
    assert superseded == (0, f"delivery {first} is superseded by {later}.\n")


def test_a_replay_names_the_delivery_made(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)

    code, output = fcon("deliveries", "replay", str(delivery_id), "--reason", "the ERP lost it", *ENV)

    assert code == 0, output
    made = output.removeprefix("replay ").split(" ")[0]
    assert output == f"replay {made} of delivery {delivery_id} made.\n"
    assert erp.read(UUID(made)).reason == "the ERP lost it"


def test_an_applied_delivery_is_to_be_reversed(fcon: Fcon, staging: Callable[[Role], None], store: Store):
    staging(Role.OPERATOR)
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(store, DEFAULT, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)

    reversed_ = fcon("deliveries", "reverse", str(delivery_id), "--reason", "posted twice", *ENV)

    assert reversed_ == (0, f"delivery {delivery_id} is to be reversed.\n")
    assert erp.read(delivery_id).state == "reversing"


@pytest.mark.parametrize(
    ("action", "says", "state"),
    [
        ("undo-again", "is to be undone again", "reversing"),
        ("give-up-undo", "is applied again, its undo given up: the destination may be left half undone", "applied"),
    ],
)
def test_a_stuck_undo_is_tried_again_or_given_up(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, action: str, says: str, state: str
):
    staging(Role.OPERATOR)
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(store, DEFAULT, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    erp.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = erp.started(delivery_id)
    erp.run(lambda tx: recording.fail(tx, attempt, "lasting", "period closed"))

    moved = fcon("deliveries", action, str(delivery_id), "--reason", "checked at the ERP", *ENV)

    assert moved == (0, f"delivery {delivery_id} {says}.\n")
    assert erp.read(delivery_id).state == state


def test_a_records_id_at_the_destination_is_shown(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    delivery_id = erp.seal(an_order(1001))
    answer(erp, delivery_id)

    assert fcon("deliveries", "xref", name_of(erp), "1001", *ENV) == (0, f"1001  W-1001  {delivery_id}\n")


def test_a_records_id_at_the_destination_is_corrected_as_json(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.OPERATOR)
    answer(erp, erp.seal({**an_order(1001), "order_id": "orders/1001"}))

    said = fcon("deliveries", "xref", name_of(erp), "orders/1001", "--set", "W-9", "--reason", "renumbered", *ENV)
    code, output = fcon("deliveries", "xref", name_of(erp), "orders/1001", *ENV, "--json")

    assert said == (0, f"orders/1001 on {name_of(erp)} now has the id W-9.\n")
    assert (code, as_json(output)["dest_id"]) == (0, "W-9")


def test_a_set_aside_record_is_listed_sent_again_and_another_dismissed(
    fcon: Fcon, staging: Callable[[Role], None], erp: Ledger
):
    staging(Role.OPERATOR)
    answer(erp, erp.seal(an_order(1001), an_order(1002)), "1001", "1002")
    listed = as_json(fcon("deliveries", "set-aside", name_of(erp), *ENV, "--json")[1])["records"]
    one, two = (each["id"] for each in listed)

    shown = fcon("deliveries", "set-aside", name_of(erp), *ENV)[1]
    sent = fcon("deliveries", "send-again", name_of(erp), one, *ENV)
    dismissed = fcon("deliveries", "dismiss", name_of(erp), two, "--reason", "test order", *ENV)

    assert "unknown product" in shown and one in shown
    assert sent == (0, f"set-aside record {one} is sent again.\n")
    assert dismissed == (0, f"set-aside record {two} is dismissed.\n")
    assert fcon("deliveries", "dismiss", name_of(erp), two, "--reason", "again", *ENV)[0] == 2


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        (("skip", str(uuid4())), "skip needs a reason"),
        (("show",), "show takes delivery"),
        (("supersede", str(uuid4()), "--reason", "why"), "--by is given to supersede"),
        (("retry", str(uuid4()), "--by", str(uuid4())), "--by is given to supersede"),
        (("replay", str(uuid4())), "replay needs a reason"),
        (("reverse", str(uuid4())), "reverse needs a reason"),
        (("give-up-undo", str(uuid4())), "give-up-undo needs a reason"),
        (("xref", "a-route"), "xref takes route and key"),
        (("xref", "a-route", "1001", "--set", "W-9"), "xref --set needs a reason"),
        (("skip", str(uuid4()), "--set", "W-9", "--reason", "why"), "--set is given to xref"),
    ],
)
def test_a_command_used_wrongly_says_how_to_run_it(fcon: Fcon, arguments: tuple[str, ...], says: str):
    code, output = fcon("deliveries", *arguments, *ENV)

    assert code == 2 and says in output and "Run: fcon deliveries" in output


def test_a_viewers_token_is_refused(fcon: Fcon, staging: Callable[[Role], None], erp: Ledger):
    staging(Role.VIEWER)
    delivery_id = failed(erp)

    code, output = fcon("deliveries", "skip", str(delivery_id), "--reason", "why", *ENV)

    assert code == 2 and "operator" in output
    assert erp.read(delivery_id).state == "failed"


def test_a_record_on_a_later_page_is_found_and_one_past_the_pages_looked_through_is_not(
    fcon: Fcon, staging: Callable[[Role], None], erp: Ledger, monkeypatch: pytest.MonkeyPatch, database_url: str
):
    staging(Role.OPERATOR)
    monkeypatch.setattr(browsing, "PAGE", 1)
    answer(erp, erp.seal(an_order(1001), an_order(1002), an_order(1003)), "1001", "1002", "1003")
    [newest] = as_json(fcon("deliveries", "set-aside", name_of(erp), *ENV, "--json")[1])["records"]
    with psycopg.connect(database_url) as connection:
        rows = connection.execute("SELECT id FROM fcon.set_aside_record WHERE route_id = %s", [erp.route_id]).fetchall()
    later, last = sorted(str(row[0]) for row in rows if str(row[0]) != newest["id"])

    found = fcon("deliveries", "dismiss", name_of(erp), later, "--reason", "test", *ENV)
    monkeypatch.setattr(server_deliveries, "MOST_PAGES", 1)
    beyond = fcon("deliveries", "dismiss", name_of(erp), last, "--reason", "test", *ENV)

    assert found == (0, f"set-aside record {later} is dismissed.\n")
    assert beyond[0] == 2 and "has no open set-aside record" in beyond[1]


def test_a_list_longer_than_a_page_says_how_to_list_the_older_ones(
    fcon: Fcon, staging: Callable[[Role], None], erp: Ledger, monkeypatch: pytest.MonkeyPatch
):
    staging(Role.OPERATOR)
    monkeypatch.setattr(browsing, "PAGE", 1)
    first = failed(erp)
    erp.seal(an_order(1002, day="2026-10-19"))

    newest = fcon("deliveries", "list", name_of(erp), *ENV)[1]
    place = newest.rsplit("--before ", 1)[1].split(" ")[0]
    older = fcon("deliveries", "list", name_of(erp), "--before", place, *ENV)[1]

    assert f"older ones: fcon deliveries list {name_of(erp)} --before " in newest
    assert str(first) in older and "older ones" not in older
