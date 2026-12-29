"""How change is found for a dataset: `Cursor`, `Full` or `Events`, and `Compare` (#49 point 2 and round 3; #31 points 1 and 12; #207).

- `Cursor(field, overlap=...)`: each read starts where the last one stopped, at the field's value,
  less the overlap that catches late commits; fingerprints drop the duplicates. The overlap is
  the code's value of the dataset's look-back, which an operator may change.
- `Full(delete_cap=0.2)`: each read is complete, and records it no longer finds become deletes;
  deletes above the cap (a share of the stored records) wait for an approval.
- `Events(secret=..., signature=...)`: records pushed to the hub; with a secret, each event's
  signature is checked on the server before it is stored (build 8).
- `Compare(schedule)`: a polled dataset's full comparison, on a schedule of its own (#207 decision 1);
  given as `compare=`, beside a `Cursor`, as `Events` may be given as `pushes=`.

Each is plain data the catalog keeps (`as_json`).
"""

from dataclasses import dataclass
from datetime import timedelta

from fcon_sdk.core.schedules import ScheduleError, read_schedule
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.settings import Secret

SIGNATURE_SCHEMES = {"hmac-sha256": "an HMAC-SHA256 of the request's body, hex, in X-Fcon-Signature as sha256=<hex>"}
"""The webhook signature schemes the hub checks, by the name the code gives, with how each is made."""

_UNITS = (("d", 86_400), ("h", 3_600), ("m", 60), ("s", 1))


def length_setting(length: timedelta) -> str:
    """A length of time as the catalog's settings spell it: whole days, hours, minutes or seconds (`90m`)."""
    seconds = int(length.total_seconds())
    unit, size = next((unit, size) for unit, size in _UNITS if seconds % size == 0)
    return f"{seconds // size}{unit}"


@dataclass(frozen=True)
class Cursor:
    """Change found by a field that grows with each change, such as `updated_at`, read again over `overlap`."""

    field: str
    overlap: timedelta | None = None

    def __post_init__(self) -> None:
        if self.overlap is not None and (self.overlap < timedelta(0) or self.overlap % timedelta(seconds=1)):
            raise FlowCodeError(
                "bad-overlap",
                f"Cursor({self.field!r})",
                f"an overlap of {self.overlap} is not a whole number of seconds from 0 up",
                "Give a timedelta such as timedelta(minutes=10).",
            )

    def as_json(self) -> dict[str, object]:
        """The change detection as the catalog keeps it."""
        return {"kind": "cursor", "field": self.field}


@dataclass(frozen=True)
class Full:
    """Change found by comparing complete reads; deletes above `delete_cap` of the stored records are held."""

    delete_cap: float = 0.2

    def __post_init__(self) -> None:
        if isinstance(self.delete_cap, bool) or not 0 < self.delete_cap <= 1:
            raise FlowCodeError(
                "bad-delete-cap",
                "Full",
                f"a delete cap of {self.delete_cap!r} is not a share above 0 and up to 1",
                "Give a share such as 0.2, for 20% of the stored records.",
            )

    def as_json(self) -> dict[str, object]:
        """The change detection as the catalog keeps it."""
        return {"kind": "full", "delete_cap": self.delete_cap}


@dataclass(frozen=True)
class Events:
    """Change pushed to the hub as events; `secret` and `signature` verify a webhook's events."""

    secret: Secret | None = None
    signature: str | None = None

    def __post_init__(self) -> None:
        if (self.secret is None) != (self.signature is None):
            raise FlowCodeError(
                "half-a-signature",
                "Events",
                "a webhook's signature needs both its secret and its scheme",
                'Give both, such as Events(secret=Secret("shop_webhook"), signature="hmac-sha256"), or neither.',
            )
        if self.signature is not None and self.signature not in SIGNATURE_SCHEMES:
            raise FlowCodeError(
                "unknown-signature",
                "Events",
                f"the hub checks no signature scheme named {self.signature!r}",
                f"Name one the hub knows: {', '.join(SIGNATURE_SCHEMES)}.",
            )

    def as_json(self) -> dict[str, object]:
        """The change detection as the catalog keeps it: the secret by its name only."""
        secret = None if self.secret is None else self.secret.name
        return {"kind": "events", "secret": secret, "signature": self.signature}


@dataclass(frozen=True)
class Compare:
    """A full comparison of a polled dataset, started on `schedule`: five cron fields or an interval (#207 decision 1)."""

    schedule: str

    def __post_init__(self) -> None:
        try:
            read_schedule(self.schedule)
        except ScheduleError as err:
            raise FlowCodeError(
                "bad-schedule",
                f"Compare({self.schedule!r})",
                str(err),
                'Give five cron fields, such as "0 2 * * *", or an interval from every 1m to every 366d.',
            ) from None

    def as_json(self) -> dict[str, object]:
        """The comparison as the catalog keeps it: its schedule in its canonical spelling."""
        return {"schedule": str(read_schedule(self.schedule))}


type ChangeDetection = Cursor | Full | Events
