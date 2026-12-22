"""`fcon workers [--json]`: the list of workers (running-work; engine-workers, design decisions 5 and 6).

It prints what the server's list of workers gives (`fcon_server.worker.listing`), the one the
workers page will show: the workers not stopped, how each runs its package hosts, those gone, the work waiting to run by kind
(plan, read, seal, deliver), and the package versions waiting reads and deliveries need that no
live worker hosts; and the server scheduling, since when (scheduler design decision 1). It acts as
`system:cli` in the request's tenant.
"""

import json
from typing import TextIO

from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings
from fcon_cli.table import print_table
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.listing import WorkerListing, list_workers


def _hosted_json(hosted: tuple[Hosted, ...]) -> list[dict[str, str]]:
    """Package versions as the JSON answer gives them: {"package", "version"} each."""
    return [{"package": each.package, "version": each.version} for each in hosted]


def listing_json(listing: WorkerListing) -> dict[str, object]:
    """The list as `fcon workers --json` answers it.

    {"workers": [...], "unhosted": [...], "waiting": {kind: n}, "scheduler": {"server", "since", "term"} or null};
    each worker's "isolation" is isolated, unisolated, development, or null for one of an earlier release.
    """
    workers = [
        {
            "id": str(worker.id),
            "code_version": worker.code_version,
            "hosts": _hosted_json(worker.hosts),
            "last_heard_from": worker.last_heard_at.isoformat(),
            "gone": worker.is_gone,
            "isolation": worker.isolation,
        }
        for worker in listing.workers
    ]
    scheduler = listing.scheduling
    return {
        "workers": workers,
        "unhosted": _hosted_json(listing.unhosted),
        "waiting": dict(listing.waiting),
        "scheduler": None
        if scheduler is None
        else {"server": scheduler.server, "since": scheduler.since.isoformat(), "term": scheduler.term},
    }


HEADINGS = ("WORKER", "CODE", "HOSTS", "ISOLATION", "LAST HEARD FROM", "STATE")


def _print_workers(listing: WorkerListing, out: TextIO) -> None:
    """Print on `out` the workers as a table: each one's id, code version, hosts, last heartbeat and state."""
    if not listing.workers:
        print("no worker is running.", file=out)
        return
    rows = [
        (
            str(worker.id),
            worker.code_version,
            ", ".join(f"{each.package} {each.version}" for each in worker.hosts),
            worker.isolation or "-",
            worker.last_heard_at.isoformat(timespec="seconds"),
            "gone" if worker.is_gone else "running",
        )
        for worker in listing.workers
    ]
    print_table([HEADINGS, *rows], out)


def _print_text(listing: WorkerListing, out: TextIO) -> None:
    """Print on `out` the workers, the waiting work by kind, who schedules, then each version waiting work needs and no worker hosts."""
    _print_workers(listing, out)
    print("waiting: " + ", ".join(f"{count} {kind}" for kind, count in listing.waiting.items()), file=out)
    scheduler = listing.scheduling
    if scheduler is None:
        print("no server schedules.", file=out)
    else:
        print(f"scheduling: {scheduler.server} since {scheduler.since.isoformat()}", file=out)
    for each in listing.unhosted:
        print(f"no worker hosts {each.package} {each.version}, which waiting work needs.", file=out)


def show_list(settings: DatabaseSettings, out: TextIO, *, as_json: bool) -> None:
    """Print on `out` the list of workers, as JSON or as a table."""
    listing = list_workers(open_store(settings), cli_caller())
    if as_json:
        print(json.dumps(listing_json(listing)), file=out)
    else:
        _print_text(listing, out)
