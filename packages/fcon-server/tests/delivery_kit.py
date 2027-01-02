"""What the tests of a route's pages do to its deliveries, imported by name (pytest's `pythonpath`).

`answer` sends a delivery whole, the destination refusing the records named; `fail` tries it once,
which fails for good; `try_again` tries it once, which fails to be tried again; `remove_held` has the destination delete a record, in a delivery that an
approver released.
"""

from dataclasses import replace
from uuid import UUID

from server_kit import Ledger, an_order, kept_of, list_holds

from fcon_server.delivery import deciding, recording, sending
from fcon_server.delivery.holding import ToHold
from fcon_server.store.transaction import Transaction
from fcon_server.users.rights import Caller, Role

UNKNOWN = "unknown product"


def answer(ledger: Ledger, delivery_id: UUID, *refused: str, reason: str = UNKNOWN) -> None:
    """Sends the delivery, the destination refusing the records of these keys, saying `reason`."""
    attempt = ledger.started(delivery_id)

    def send(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            answers = [
                recording.Answer.to(each, "refused", reason=reason)
                if each.key in refused
                else recording.Answer.to(each, "applied", dest_id=f"W-{each.key}")
                for each in sending.block_changes(tx, attempt, block.number).changes
            ]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    ledger.run(send)


def fail(ledger: Ledger, delivery_id: UUID, message: str = "no answer") -> None:
    """Tries the delivery once, which fails for good, saying `message`."""
    attempt = ledger.started(delivery_id)
    ledger.run(lambda tx: recording.fail(tx, attempt, "lasting", message))


def stick_undo(ledger: Ledger, delivery_id: UUID, message: str = "period closed") -> None:
    """Has the reversing delivery's undo refused for good, saying `message`, and its task failed, as a worker leaves both."""
    fail(ledger, delivery_id, message)

    def end(tx: Transaction) -> None:
        tx.execute(
            "UPDATE fcon.task SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )

    ledger.run(end)


def try_again(ledger: Ledger, delivery_id: UUID, message: str = "timed out") -> None:
    """Tries the delivery once, which fails with an error worth trying again, saying `message`."""
    attempt = ledger.started(delivery_id)
    ledger.run(lambda tx: recording.fail(tx, attempt, "passing", message))


def remove_held(ledger: Ledger, key: str) -> UUID:
    """Holds the delete of a record of the route's newest slice, approves it and delivers it; gives that delivery.

    The orders 1001 and 1002 are sent again in the delivery it is taken out of.
    """
    attempt = ledger.started(ledger.seal(an_order(1001, amount="10.50"), an_order(1002)))
    changes = ledger.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    [gone] = [each for each in changes if each.key == key]
    ledger.take_out(attempt, ToHold(kept_of(gone, op="delete", record=None)))
    ledger.finish_without(attempt)
    caller = Caller(replace(ledger.tenant, reason="gone"), Role.OPERATOR, may_decide_holds=True)
    [hold] = list_holds(ledger.store, caller)
    released = deciding.decide(ledger.store, caller, hold.id, approve=True, reason="gone").made
    assert released is not None
    ledger.finish_without(ledger.started(released))
    return released
