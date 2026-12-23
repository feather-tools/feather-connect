"""The environment a server runs as (server-commands, design decision 5): its name, and whether it is protected.

In a protected environment (FCON_PROTECTED), every change made through the API needs a reason: a
non-blank `reason` of at most `LONGEST_REASON` characters, which goes on the change's audit record.
A change without one is refused, and the refusal is audited, as for operator settings.
"""

import re
from dataclasses import dataclass

from fcon_server.store.tables import Table
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller

LONGEST_REASON = 500  # characters (design decision 5)
CONTROL = re.compile("[\x00-\x1f]")  # C0 controls: Postgres refuses NUL in a text, and none belongs in a name or reason


def is_plain_text(value: object, longest: int) -> bool:
    """Whether `value` is a text of at most `longest` characters, with no control character in it."""
    return isinstance(value, str) and len(value) <= longest and not CONTROL.search(value)


@dataclass(frozen=True)
class Environment:
    """The server's environment: its name (FCON_ENVIRONMENT) and whether every change needs a reason."""

    name: str
    protected: bool = False


class NeedsAReasonError(Exception):
    """A protected environment refused a change that gave no reason."""

    def __init__(self, environment: str) -> None:
        super().__init__(f"{environment} needs a reason for every change")


def require_a_reason(store: Store, caller: Caller, environment: Environment, changed: tuple[Table, str]) -> None:
    """Refuses a change in a protected environment when the caller's context gives no reason.

    `changed` is the table and row key of what would change, for the `refused` audit record,
    written in a transaction of its own before `NeedsAReasonError` is raised.
    """
    if not environment.protected or (caller.context.reason or "").strip():
        return
    refused = NeedsAReasonError(environment.name)
    table, row_key = changed
    with store.transaction(caller.context) as tx:
        tx.refuse(table, row_key, f"{refused}.")
    raise refused
