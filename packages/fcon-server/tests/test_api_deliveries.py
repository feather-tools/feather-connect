"""Deliveries and set-aside records listed, read and acted on through the API (#209, point 12b).

A route's deliveries and set-aside records come a page at a time, newest first; a delivery with
what may supersede it; retry, skip, supersede, replay and reverse at the row version read; send again
and dismiss; a record's id at the destination, seen and corrected.
Each move is the token's user's, with the body's reason, for an operator: a viewer is refused
before the body is read. The API's requests work in the tenant `default`, which the session's tests
share: each test makes a route of its own.
"""

from collections.abc import Callable
from uuid import UUID, uuid4

import psycopg
import pytest
from delivery_kit import answer, fail, try_again
from fastapi.testclient import TestClient
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import listing, operating, recording
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-deliveries")
type MakeToken = Callable[..., str]


@pytest.fixture
def erp(store: Store) -> Ledger:
    """A route of a dataset by day of its own, in the tenant `default`."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {}})
    return Ledger(store, DEFAULT, dataset_id, routes["erp"])


def name_of(route: Ledger) -> str:
    return route.run(lambda tx: listing.route_name(tx, route.route_id))


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def audited_by(database_url: str, row_key: str) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT action, created_by, reason FROM fcon.audit WHERE row_key = %s ORDER BY created_at, id", [row_key]
        ).fetchall()


def failed(route: Ledger) -> UUID:
    delivery_id = route.seal(an_order(1001))
    fail(route, delivery_id, "no answer")
    return delivery_id


# -- seeing --------------------------------------------------------------------------------------


def test_a_routes_deliveries_come_newest_first_narrowed_to_a_state(api: TestClient, make_token: MakeToken, erp: Ledger):
    first = failed(erp)
    second = erp.seal(an_order(1002, day="2026-10-19"))
    path = f"/api/v1/routes/{name_of(erp)}/deliveries"
    token = as_(make_token(Role.OPERATOR))

    every = api.get(path, headers=token).json()
    only_failed = api.get(path, params={"state": "failed"}, headers=token).json()

    assert [each["id"] for each in every["deliveries"]] == [str(second), str(first)]
    assert (every["older"], [each["id"] for each in only_failed["deliveries"]]) == (None, [str(first)])


@pytest.mark.parametrize(("asked", "says"), [({"state": "lost-ish"}, "state"), ({"before": "nowhere"}, "before")])
def test_a_list_asked_wrongly_is_refused(
    api: TestClient, make_token: MakeToken, erp: Ledger, asked: dict[str, str], says: str
):
    answered = api.get(
        f"/api/v1/routes/{name_of(erp)}/deliveries", params=asked, headers=as_(make_token(Role.OPERATOR))
    )

    assert answered.status_code == 422
    assert says in answered.json()["error"]["message"]


def test_a_route_named_too_long_is_refused(api: TestClient, make_token: MakeToken):
    answered = api.get(f"/api/v1/routes/{'r' * 301}/deliveries", headers=as_(make_token(Role.OPERATOR)))

    assert answered.status_code == 422


def test_a_delivery_shows_its_state_attempts_and_row_version(api: TestClient, make_token: MakeToken, erp: Ledger):
    delivery_id = failed(erp)

    shown = api.get(f"/api/v1/deliveries/{delivery_id}", headers=as_(make_token(Role.OPERATOR))).json()

    assert (shown["state"], shown["attempts"][0]["error"]) == ("failed", "no answer")
    assert shown["row_version"] == erp.read(delivery_id).row_version


def test_a_viewer_may_not_see_deliveries(api: TestClient, make_token: MakeToken, erp: Ledger):
    delivery_id = failed(erp)
    token = as_(make_token(Role.VIEWER))

    assert api.get(f"/api/v1/deliveries/{delivery_id}", headers=token).status_code == 403
    assert api.get(f"/api/v1/routes/{name_of(erp)}/deliveries", headers=token).status_code == 403


def test_a_delivery_the_tenant_has_not_is_not_found(api: TestClient, make_token: MakeToken):
    assert api.get(f"/api/v1/deliveries/{uuid4()}", headers=as_(make_token(Role.OPERATOR))).status_code == 404


# -- moves of a delivery ---------------------------------------------------------------------------


def test_a_failed_delivery_is_retried_at_the_version_read(
    api: TestClient, make_token: MakeToken, erp: Ledger, database_url: str
):
    delivery_id = failed(erp)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "the ERP is back"}

    shown = api.post(f"/api/v1/deliveries/{delivery_id}/retry", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (shown.status_code, shown.json()["state"]) == (200, "waiting")
    [(action, by, reason)] = [each for each in audited_by(database_url, str(delivery_id)) if each[0] == "update"][-1:]
    assert (action, str(by).startswith("token:"), reason) == ("update", True, "the ERP is back")


def test_a_skip_names_its_catch_up_and_keeps_why(api: TestClient, make_token: MakeToken, erp: Ledger):
    delivery_id = failed(erp)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "sent by hand"}

    answered = api.post(f"/api/v1/deliveries/{delivery_id}/skip", json=body, headers=as_(make_token(Role.OPERATOR)))

    shown = answered.json()
    assert (shown["delivery"]["state"], shown["delivery"]["reason"]) == ("skipped", "sent by hand")
    assert shown["catch_up"] is not None and shown["delivery"]["caught_up_by"]["id"] == shown["catch_up"]


def test_a_delivery_is_skipped_between_its_tries_and_not_while_a_try_sends(
    api: TestClient, make_token: MakeToken, erp: Ledger
):
    retrying = erp.seal(an_order(1001))
    try_again(erp, retrying, "timed out")
    sending = erp.seal(an_order(1002, day="2026-10-19"))
    erp.started(sending)
    token = as_(make_token(Role.OPERATOR))

    skipped = api.post(
        f"/api/v1/deliveries/{retrying}/skip",
        json={"row_version": erp.read(retrying).row_version, "reason": "by hand"},
        headers=token,
    )
    refused = api.post(
        f"/api/v1/deliveries/{sending}/skip",
        json={"row_version": erp.read(sending).row_version, "reason": "by hand"},
        headers=token,
    )

    assert skipped.json()["delivery"]["state"] == "skipped"
    assert (refused.status_code, refused.json()["error"]["message"]) == (
        409,
        "a try is sending now; skip after it ends",
    )


def test_a_skip_without_a_reason_is_refused(api: TestClient, make_token: MakeToken, erp: Ledger):
    delivery_id = failed(erp)

    answered = api.post(
        f"/api/v1/deliveries/{delivery_id}/skip",
        json={"row_version": erp.read(delivery_id).row_version},
        headers=as_(make_token(Role.OPERATOR)),
    )

    assert (answered.status_code, answered.json()["error"]["code"]) == (422, "needs-a-reason")


def test_a_move_at_an_old_version_is_refused(api: TestClient, make_token: MakeToken, erp: Ledger):
    delivery_id = failed(erp)
    body = {"row_version": erp.read(delivery_id).row_version - 1, "reason": "late"}

    answered = api.post(f"/api/v1/deliveries/{delivery_id}/skip", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert answered.status_code == 409


def test_a_failed_delivery_is_superseded_by_a_later_one(api: TestClient, make_token: MakeToken, erp: Ledger):
    first = failed(erp)
    later = erp.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])
    shown = api.get(f"/api/v1/deliveries/{first}", headers=as_(make_token(Role.OPERATOR))).json()
    body = {"row_version": shown["row_version"], "by": shown["later"][0]["id"], "reason": "the full read"}

    answered = api.post(f"/api/v1/deliveries/{first}/supersede", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answered.json()["state"], answered.json()["superseded_by"]["id"]) == ("superseded", str(later))


def test_a_supersede_refused_by_the_ledger_says_why(api: TestClient, make_token: MakeToken, erp: Ledger):
    first = failed(erp)
    later = erp.seal(an_order(1001, amount="12.00"))
    body = {"row_version": erp.read(first).row_version, "by": str(later), "reason": "why"}

    answered = api.post(f"/api/v1/deliveries/{first}/supersede", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answered.status_code, answered.json()["error"]["code"]) == (409, "move-refused")
    assert "holds only changes" in answered.json()["error"]["message"]


@pytest.mark.parametrize("by", [None, "not-an-id"])
def test_a_supersede_by_no_delivery_is_refused(api: TestClient, make_token: MakeToken, erp: Ledger, by: str | None):
    first = failed(erp)
    body = {"row_version": erp.read(first).row_version, "by": by, "reason": "why"}

    answered = api.post(f"/api/v1/deliveries/{first}/supersede", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert answered.status_code == 422


def test_a_replay_names_the_delivery_made(api: TestClient, make_token: MakeToken, erp: Ledger, database_url: str):
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "the ERP lost it"}

    answered = api.post(f"/api/v1/deliveries/{delivery_id}/replay", json=body, headers=as_(make_token(Role.OPERATOR)))

    shown = answered.json()
    assert (answered.status_code, shown["delivery"]["id"]) == (200, str(delivery_id))
    assert erp.read(UUID(shown["replay"])).reason == "the ERP lost it"
    [(by, reason)] = [(each[1], each[2]) for each in audited_by(database_url, shown["replay"]) if each[0] == "insert"]
    assert (str(by).startswith("token:"), reason) == (True, "the ERP lost it")


@pytest.mark.parametrize("move", ["replay", "reverse"])
def test_a_replay_or_a_reverse_without_a_reason_is_refused(
    api: TestClient, make_token: MakeToken, erp: Ledger, move: str
):
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)

    answered = api.post(
        f"/api/v1/deliveries/{delivery_id}/{move}",
        json={"row_version": erp.read(delivery_id).row_version},
        headers=as_(make_token(Role.OPERATOR)),
    )

    assert (answered.status_code, answered.json()["error"]["code"]) == (422, "needs-a-reason")


def test_an_applied_delivery_is_to_be_reversed(api: TestClient, make_token: MakeToken, store: Store):
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(store, DEFAULT, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "posted twice"}

    answered = api.post(f"/api/v1/deliveries/{delivery_id}/reverse", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answered.status_code, answered.json()["state"], answered.json()["reason"]) == (
        200,
        "reversing",
        "posted twice",
    )


def test_a_reverse_the_destination_cannot_make_is_refused(api: TestClient, make_token: MakeToken, erp: Ledger):
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "posted twice"}

    answered = api.post(f"/api/v1/deliveries/{delivery_id}/reverse", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answered.status_code, answered.json()["error"]["code"]) == (409, "move-refused")


def stuck_undo(store: Store) -> tuple[Ledger, UUID]:
    """An applied delivery whose undo the destination refused for good: reversing, saying it is stuck."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(store, DEFAULT, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    erp.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    attempt = erp.started(delivery_id)
    erp.run(lambda tx: recording.fail(tx, attempt, "lasting", "period closed"))
    return erp, delivery_id


def test_a_stuck_undo_is_tried_again_saying_why(
    api: TestClient, make_token: MakeToken, store: Store, database_url: str
):
    erp, delivery_id = stuck_undo(store)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "period reopened"}

    answered = api.post(
        f"/api/v1/deliveries/{delivery_id}/undo-again", json=body, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answered.status_code, answered.json()["state"], answered.json()["reason"]) == (
        200,
        "reversing",
        "period reopened",
    )
    assert "period reopened" in [each[2] for each in audited_by(database_url, str(delivery_id))]


def test_a_stuck_undo_given_up_is_applied_saying_the_destination_may_be_half_undone(
    api: TestClient, make_token: MakeToken, store: Store
):
    erp, delivery_id = stuck_undo(store)
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "left as posted"}

    answered = api.post(
        f"/api/v1/deliveries/{delivery_id}/give-up-undo", json=body, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answered.status_code, answered.json()["state"], answered.json()["reason"]) == (
        200,
        "applied",
        operating.GAVE_UP + "left as posted",
    )


@pytest.mark.parametrize("move", ["undo-again", "give-up-undo"])
def test_a_stuck_undo_moved_without_a_reason_or_at_an_old_version_is_refused(
    api: TestClient, make_token: MakeToken, store: Store, move: str
):
    erp, delivery_id = stuck_undo(store)
    version, token = erp.read(delivery_id).row_version, as_(make_token(Role.OPERATOR))
    path = f"/api/v1/deliveries/{delivery_id}/{move}"

    unsaid = api.post(path, json={"row_version": version}, headers=token)
    stale = api.post(path, json={"row_version": version - 1, "reason": "period reopened"}, headers=token)

    assert (unsaid.status_code, stale.status_code, erp.read(delivery_id).state) == (422, 409, "reversing")


def test_an_undo_still_to_be_tried_is_not_moved_through_the_api(api: TestClient, make_token: MakeToken, store: Store):
    dataset_id, routes = a_catalog(store, DEFAULT, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(store, DEFAULT, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    erp.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    body = {"row_version": erp.read(delivery_id).row_version, "reason": "left as posted"}

    answered = api.post(
        f"/api/v1/deliveries/{delivery_id}/give-up-undo", json=body, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answered.status_code, answered.json()["error"]["code"]) == (409, "move-refused")


@pytest.mark.parametrize("move", ["retry", "skip", "supersede", "replay", "reverse", "undo-again", "give-up-undo"])
def test_a_viewer_is_refused_every_move_before_its_body(api: TestClient, make_token: MakeToken, erp: Ledger, move: str):
    delivery_id = failed(erp)

    answered = api.post(f"/api/v1/deliveries/{delivery_id}/{move}", content=b"{", headers=as_(make_token(Role.VIEWER)))

    assert answered.status_code == 403
    assert erp.read(delivery_id).state == "failed"


# -- set-aside records -------------------------------------------------------------------------------


def test_a_set_aside_record_is_listed_then_dismissed_saying_why(api: TestClient, make_token: MakeToken, erp: Ledger):
    answer(erp, erp.seal(an_order(1001)), "1001")
    path, token = f"/api/v1/routes/{name_of(erp)}/set-aside", as_(make_token(Role.OPERATOR))
    [record] = api.get(path, headers=token).json()["records"]
    body = {"row_version": record["row_version"], "reason": "test order"}

    refused = api.post(f"{path}/{record['id']}/dismiss", json={"row_version": record["row_version"]}, headers=token)
    done = api.post(f"{path}/{record['id']}/dismiss", json=body, headers=token)

    assert (refused.status_code, done.json()) == (422, {"record": record["id"], "state": "dismissed"})
    [after] = api.get(path, params={"state": "dismissed"}, headers=token).json()["records"]
    assert (after["state"], after["reason"]) == ("dismissed", "test order")


def test_a_set_aside_record_is_sent_again(api: TestClient, make_token: MakeToken, erp: Ledger):
    answer(erp, erp.seal(an_order(1001)), "1001")
    path, token = f"/api/v1/routes/{name_of(erp)}/set-aside", as_(make_token(Role.OPERATOR))
    [record] = api.get(path, headers=token).json()["records"]
    before = len(erp.deliveries())

    done = api.post(f"{path}/{record['id']}/send-again", json={"row_version": record["row_version"]}, headers=token)

    assert (done.json()["state"], len(erp.deliveries())) == ("retrying", before + 1)


@pytest.mark.parametrize("move", ["send-again", "dismiss"])
def test_a_viewer_is_refused_a_set_aside_move(api: TestClient, make_token: MakeToken, erp: Ledger, move: str):
    path = f"/api/v1/routes/{name_of(erp)}/set-aside/{uuid4()}/{move}"

    assert api.post(path, content=b"{", headers=as_(make_token(Role.VIEWER))).status_code == 403


# -- a record's id at the destination ---------------------------------------------------------------


@pytest.mark.parametrize("key", ["1001", "orders/1001"])
def test_a_keys_id_at_the_destination_is_shown_then_corrected(
    api: TestClient, make_token: MakeToken, erp: Ledger, key: str
):
    delivery_id = erp.seal({**an_order(1001), "order_id": key})
    answer(erp, delivery_id)
    path, token = f"/api/v1/routes/{name_of(erp)}/cross-references", as_(make_token(Role.OPERATOR))
    shown = api.get(path, params={"key": key}, headers=token).json()
    body = {
        "key": key,
        "id": shown["id"],
        "dest_id": "W-9",
        "row_version": shown["row_version"],
        "reason": "renumbered",
    }

    corrected = api.post(path, json=body, headers=token)

    assert {name: shown[name] for name in ("key", "dest_id", "delivery_id")} == {
        "key": key,
        "dest_id": f"W-{key}",
        "delivery_id": str(delivery_id),
    }
    assert corrected.json() == shown | {"dest_id": "W-9", "row_version": shown["row_version"] + 1}
    assert api.get(path, params={"key": key}, headers=token).json() == corrected.json()


def test_a_key_the_route_holds_no_id_of_is_not_found(api: TestClient, make_token: MakeToken, erp: Ledger):
    answered = api.get(
        f"/api/v1/routes/{name_of(erp)}/cross-references", params={"key": "404"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert answered.status_code == 404


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"reason": None}, 422),
        ({"dest_id": None}, 422),
        ({"key": None}, 422),
        ({"id": "not-an-id"}, 422),
        ({"row_version": 0}, 409),  # an old version
        ({"id": "00000000-0000-0000-0000-000000000000"}, 409),  # not the row read
    ],
)
def test_an_id_corrected_wrongly_is_refused(
    api: TestClient, make_token: MakeToken, erp: Ledger, change: dict[str, object], status: int
):
    answer(erp, erp.seal(an_order(1001)))
    path, token = f"/api/v1/routes/{name_of(erp)}/cross-references", as_(make_token(Role.OPERATOR))
    shown = api.get(path, params={"key": "1001"}, headers=token).json()
    body = {"key": "1001", "id": shown["id"], "dest_id": "W-9", "row_version": shown["row_version"], "reason": "why"}

    assert api.post(path, json=body | change, headers=token).status_code == status


def test_a_viewer_is_refused_correcting_an_id_before_its_body(api: TestClient, make_token: MakeToken, erp: Ledger):
    path = f"/api/v1/routes/{name_of(erp)}/cross-references"

    assert api.post(path, content=b"{", headers=as_(make_token(Role.VIEWER))).status_code == 403
