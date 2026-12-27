"""Where a changes-only read starts: the slice's position, less the dataset's look-back in force (stored-data, HC-04).

A row can become visible late, with a change time before the last one read. So a read starts the
look-back before where the last one stopped, and the hub's fingerprints drop the rows read again.
`starts_from` takes the look-back in force, the operator's, else the code's, off a position that
is a time or a day, or an object whose `at` is one, such as `{"at": <time>, "of": <what was read>}`.
Any other position is its source's own, and is left as it is.
"""

import re
from datetime import datetime, timedelta
from uuid import UUID

from fcon_sdk.values import JsonValue
from fcon_server.catalog.known_settings import length_of
from fcon_server.store.transaction import Transaction
from fcon_server.worker.dataset_settings import dataset_settings

_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?P<time>[T ].+)?")


def starts_from(tx: Transaction, dataset_id: UUID, position: JsonValue) -> JsonValue:
    """Where the dataset's next changes-only read starts, its slice being read up to `position`."""
    return less_look_back(position, length_of(dataset_settings(tx, dataset_id)("look-back")))


def less_look_back(position: JsonValue, look_back: timedelta) -> JsonValue:
    """The position `look_back` earlier when it is a time, a day (then a whole day) or an object with one `at`; else as it is."""
    if isinstance(position, dict) and "at" in position:
        return {**position, "at": less_look_back(position["at"], look_back)}
    found = _TIME.fullmatch(position) if look_back and isinstance(position, str) else None
    if found is None:
        return position
    try:
        start = datetime.fromisoformat(found.group()) - look_back
    except ValueError, OverflowError:  # no such day, or before the first one
        return position
    return start.isoformat() if found["time"] else start.date().isoformat()
