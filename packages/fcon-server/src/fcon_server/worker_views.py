"""What the Workers page prints: the list of workers, as `fcon workers` gives it (packages-flows-workers-pages; spec: running-work).

A frozen dataclass of texts, so the template only prints. How a worker keeps package hosts apart
shows only to a role that may see it (host-isolation, decision 8).
"""

from dataclasses import dataclass

from fcon_server.run_views import KIND_NAMES, WORKERS_PATH, Fact, Shell, Who, shell, when
from fcon_server.users.rights import Action
from fcon_server.worker.listing import WorkerListing, unhosted_words


@dataclass(frozen=True)
class WorkerLine:
    """A worker as the page lists it: its id, whether it is gone, its code version, what it hosts, when last heard from."""

    id: str
    state: str
    badge: str
    code_version: str
    hosts: tuple[str, ...]
    isolation: str
    last_heard_at: str


@dataclass(frozen=True)
class WorkersView:
    """The Workers page: the versions no worker hosts, the workers, the waiting work by kind, and who schedules."""

    shell: Shell
    unhosted: tuple[str, ...]
    shows_isolation: bool
    lines: tuple[WorkerLine, ...]
    waiting: tuple[Fact, ...]
    empty: str = "No worker is running."


def workers_view(who: Who, listing: WorkerListing) -> WorkersView:
    """The Workers page for `who`."""
    lines = tuple(
        WorkerLine(
            id=str(each.id),
            state="gone" if each.is_gone else "running",
            badge="state-failed" if each.is_gone else "state-succeeded",
            code_version=each.code_version,
            hosts=tuple(f"{hosted.package} {hosted.version}" for hosted in each.hosts),
            isolation=each.isolation or "–",
            last_heard_at=when(each.last_heard_at),
        )
        for each in listing.workers
    )
    unhosted = [unhosted_words(each) for each in listing.unhosted]
    scheduler = listing.scheduling
    scheduling = "no server schedules" if scheduler is None else f"{scheduler.server}, since {when(scheduler.since)}"
    return WorkersView(
        shell=shell(who, current=WORKERS_PATH, heading="Workers", path=WORKERS_PATH),
        unhosted=tuple(f"{words[:1].upper()}{words[1:]}." for words in unhosted),
        shows_isolation=who.may(Action.SEE_HOST_ISOLATION),
        lines=lines,
        waiting=(
            *(Fact(KIND_NAMES[kind], str(count)) for kind, count in listing.waiting.items()),
            Fact("Scheduling", scheduling),
        ),
    )
