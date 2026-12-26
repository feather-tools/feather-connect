"""The calls that write a record, and the ways a call sent twice does no harm (design decision 6).

A flow gives each call as a `Call`, and one way for its repeats: `SetById` (the call names the
record, so a second one sets it again), `IdempotencyKey` (the API does the work of one key once),
`ExternalId` (the API keeps one record for an id of ours) or `SearchFirst` (we look before we
create). Each is plain data, checked when it is made; `writing` does what it says.
"""

from dataclasses import dataclass
from typing import ClassVar

from fcon_connector_http.calls import ID, KEY, checked_key_path, checked_path
from fcon_sdk.connectors import RepeatSafe
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.sign_in_choice import is_header_name

METHODS = ("PUT", "POST", "PATCH", "DELETE")  # the methods that write
_CALLS_OWN_HEADERS = frozenset({"accept", "authorization", "content-type"})  # beside those the kit keeps for a call


@dataclass(frozen=True)
class Call:
    """A call that writes a record: its `method` and its `path`.

    In the path `{key}` is the record's key in the hub, `{id}` the id the API gave when it created it.
    """

    method: str
    path: str

    def __post_init__(self) -> None:
        if self.method not in METHODS:
            raise FlowCodeError(
                "bad-method", "Call", f"{self.method!r} is no method that writes", f"Give one of {', '.join(METHODS)}."
            )
        checked_path("Call", self.path)

    @property
    def names_the_record(self) -> bool:
        """Whether its path says which record it writes."""
        return KEY in self.path or ID in self.path

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


@dataclass(frozen=True)
class SetById:
    """The call sets the record whole by its id, so sending it again sets the same record to the same values."""

    way: ClassVar[RepeatSafe] = "update_by_key"


@dataclass(frozen=True)
class IdempotencyKey:
    """Each change is sent with a key of its own in `header`, the same on every try; the API does it once."""

    header: str = "Idempotency-Key"
    way: ClassVar[RepeatSafe] = "idempotency_key"

    def __post_init__(self) -> None:
        if not is_header_name(self.header) or self.header.lower() in _CALLS_OWN_HEADERS:
            raise FlowCodeError(
                "bad-idempotency-header",
                "IdempotencyKey",
                f"{self.header!r} can't carry an idempotency key",
                "Give the header the API reads it from, such as Idempotency-Key.",
            )


@dataclass(frozen=True)
class ExternalId:
    """The record is sent with an id of ours in its `field`, and the API keeps one record for each."""

    field: str
    way: ClassVar[RepeatSafe] = "external_id"

    def __post_init__(self) -> None:
        if not isinstance(self.field, str) or not self.field:  # pyright: ignore[reportUnnecessaryIsInstance]  # flow code
            raise FlowCodeError(
                "bad-external-id",
                "ExternalId",
                f"{self.field!r} names no field",
                "Give the API's field for an id of the sender's, such as external_id.",
            )


@dataclass(frozen=True)
class SearchFirst:
    """The API is searched for the record at `find`, a path that holds `{key}`, before one is created.

    `records` is the dotted place of what it found, None when the answer itself is the list, or the
    one record; `key` the field of a found record that holds ours, the operation's key unless given.
    """

    find: str
    records: str | None = None
    key: str | None = None
    way: ClassVar[RepeatSafe] = "search_first"

    def __post_init__(self) -> None:
        checked_key_path("find", self.find)
        for option, given in (("records", self.records), ("key", self.key)):
            if given is not None and (not isinstance(given, str) or not given):  # pyright: ignore[reportUnnecessaryIsInstance]  # flow code
                raise FlowCodeError(
                    "bad-search",
                    f"SearchFirst {option}=",
                    f"{given!r} is no place in an answer",
                    'Give a dotted place, such as records="data.orders" and key="reference", or leave it out.',
                )


type Repeat = SetById | IdempotencyKey | ExternalId | SearchFirst
REPEATS = (SetById, IdempotencyKey, ExternalId, SearchFirst)
