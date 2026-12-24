"""What the tests of a route's pages do to its deliveries, imported by name (pytest's `pythonpath`).

`answer` sends a delivery whole, the destination refusing the records named; `fail` tries it once,
which fails for good.
"""

from uuid import UUID

from server_kit import Ledger

from fcon_server.delivery import recording, sending
from fcon_server.store.transaction import Transaction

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
