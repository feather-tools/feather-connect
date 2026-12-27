"""The calls a flow gives the operation "records", checked together when the code is loaded (design decision 6).

`WriteCalls` holds the four calls and the way of a repeat. It refuses what could write a record
twice, write every record at one address, or need an id nobody knows yet, saying what to give instead.
"""

from dataclasses import dataclass

from fcon_connector_http.calls import ID, KEY
from fcon_connector_http.repeats import REPEATS, Call, Repeat, SearchFirst, SetById
from fcon_sdk.errors import FlowCodeError

_OPERATION = "the operation records"


@dataclass(frozen=True)
class WriteCalls:
    """The calls that write a record: one that sets it, or one that creates it and one that updates it; and its delete."""

    repeat: Repeat
    set: Call | None
    create: Call | None
    update: Call | None
    delete: Call | None

    def __post_init__(self) -> None:
        for option in ("set", "create", "update", "delete"):
            _check_call(option, getattr(self, option))
        if not isinstance(self.repeat, REPEATS):  # pyright: ignore[reportUnnecessaryIsInstance]  # flow code
            raise FlowCodeError(
                "bad-repeat",
                "repeat",
                f"it is given {self.repeat!r}, which doesn't say how a call sent twice writes one record",
                "Give SetById(), IdempotencyKey(), ExternalId(field) or SearchFirst(find).",
            )
        self._check_together()
        self._check_paths()

    def _check_together(self) -> None:
        """Refuses calls that don't go together, or that the way of a repeat can't keep from writing a record twice."""
        if (self.set is None) == (self.create is None):
            raise FlowCodeError(
                "no-write-call",
                _OPERATION,
                "it needs one call that sets a record, or one that creates it",
                'Give set=Call("PUT", "/orders/{key}"), or create=Call("POST", "/orders") with update= beside it.',
            )
        if self.update is not None and self.create is None:
            raise FlowCodeError(
                "update-without-create",
                _OPERATION,
                "a call that updates is given, and none that creates",
                "Give create= beside it, or only set=.",
            )
        if isinstance(self.repeat, SetById) and self.create is not None:
            raise FlowCodeError(
                "repeat-not-safe-for-create",
                _OPERATION,
                f"{self.create} makes a new record each time, so one sent twice could make two, and SetById() can't "
                "prevent it",
                "Give repeat=IdempotencyKey(), ExternalId(field) or SearchFirst(find), as the API allows, or set the "
                "record by its id.",
            )
        if isinstance(self.repeat, SearchFirst) and self.create is None:
            raise FlowCodeError(
                "search-without-create",
                _OPERATION,
                "a search before a create is given, and no call that creates",
                "Give create=, or repeat=SetById() with set=.",
            )

    def _check_paths(self) -> None:
        """Refuses a path that doesn't say which record it writes, or that needs the API's id before it can be known."""
        for option, call in (("set", self.set), ("update", self.update), ("delete", self.delete)):
            if call is not None and not call.names_the_record:
                raise FlowCodeError(
                    "path-without-key",
                    option,
                    f"{call} does not say which record it writes",
                    f'Write {KEY} there, the record\'s key, or {ID}, the id the API gave it, such as "/orders/{ID}". '
                    "A call that makes a new record is create=, with update= beside it for its changes.",
                )
        # A record that is set, never created, never gets an id of the API's.
        without_id = (("set", self.set), ("create", self.create), ("delete", None if self.create else self.delete))
        for option, call in without_id:
            if call is not None and ID in call.path:
                raise FlowCodeError(
                    "id-not-known-yet",
                    option,
                    f"{call} needs an id the API gives only when it creates the record",
                    f"Write {KEY}, the record's own key, there: {ID} is for the update= and delete= beside a create=.",
                )


def _check_call(option: str, call: object) -> None:
    """Refuses, as `option`, anything that is neither a call nor left out."""
    if call is not None and not isinstance(call, Call):
        raise FlowCodeError(
            "bad-call",
            option,
            f"it is given {call!r}",
            'Give Call(method, path), such as Call("PUT", "/orders/{key}").',
        )
