"""The engine's numbers, handed in by its caller on every call (engine-core proposal, "Settings passed in").

The operator settings (#34) will supply them; until then the caller takes `default_settings()`,
#42's defaults.
"""

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class Settings:
    """How long a claim's lease lasts and how often it is renewed, how many tasks of one flow may be claimed at once.

    `tries` is how many attempts a task gets for passing errors before it fails; the waits
    between them grow from `first_wait` to at most `longest_wait`; a "retry after" from the other
    system is honoured up to `retry_after_cap`. A database error spends no try: the task fails once
    its database errors have lasted `database_retry_for` (#202 group 1 D).
    """

    lease: timedelta
    renew_every: timedelta
    cap_per_flow: int
    tries: int
    first_wait: timedelta
    longest_wait: timedelta
    retry_after_cap: timedelta
    database_retry_for: timedelta = timedelta(minutes=15)


def default_settings() -> Settings:
    """#42's defaults: a 30 s lease renewed every 10 s; 6 tries over about 30 minutes (waits of 1, 2, 4, 8 and 15).

    #42 gives no number for the cap per flow or the "retry after" cap: 10 tasks, and the longest
    wait, until the operator settings (#34) set them.
    """
    return Settings(
        lease=timedelta(seconds=30),
        renew_every=timedelta(seconds=10),
        cap_per_flow=10,
        tries=6,
        first_wait=timedelta(minutes=1),
        longest_wait=timedelta(minutes=15),
        retry_after_cap=timedelta(minutes=15),
    )
