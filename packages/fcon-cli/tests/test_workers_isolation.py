"""How each worker runs its package hosts, in `fcon workers` (host-isolation, design decision 7).

`isolated` (each host a pool user), `unisolated` (on purpose, FCON_HOSTS_UNISOLATED) or
`development` (no pool); a worker of a release before it says nothing. The database tests of
`fcon workers` read it from the worker's row; here the list is made by hand.
"""

from datetime import UTC, datetime
from uuid import UUID

from fcon_cli.workers import listing_json
from fcon_server.worker.listing import ListedWorker, WorkerListing

WAITING = {"plan": 0, "read": 0, "seal": 0, "deliver": 0}


def _listing(isolation: str | None) -> WorkerListing:
    """A list of one live worker hosting nothing, running its hosts as `isolation` says."""
    worker = ListedWorker(UUID(int=1), "0.0.0", (), datetime(2026, 12, 21, tzinfo=UTC), False, isolation)
    return WorkerListing((worker,), (), WAITING, None)


def test_the_json_list_says_how_each_worker_runs_its_hosts() -> None:
    assert listing_json(_listing("unisolated"))["workers"] == [
        {
            "id": str(UUID(int=1)),
            "code_version": "0.0.0",
            "hosts": [],
            "last_heard_from": "2026-12-21T00:00:00+00:00",
            "gone": False,
            "isolation": "unisolated",
        }
    ]


def test_a_worker_of_an_earlier_release_says_nothing_of_it() -> None:
    workers = listing_json(_listing(None))["workers"]

    assert workers == [
        {
            "id": str(UUID(int=1)),
            "code_version": "0.0.0",
            "hosts": [],
            "last_heard_from": "2026-12-21T00:00:00+00:00",
            "gone": False,
            "isolation": None,
        }
    ]
