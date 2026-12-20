"""Which version a retried task runs on (package-switch, design decision 6; #64 round 2).

A retry keeps the task's version, so a run finishes on the code it started on (R2.19). A version
the registry holds but no longer installs can't run: the retry is refused, naming it, unless the
operator chooses to run it on the package's switched-on version, which the task's audit record
then shows. A version the registry does not hold (a folder recorded by hand in development)
retries as before. `version_to_run` is the rule; `task_version` reads what it needs. For the
retry service (`fcon_server.api.runs.retry`).
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.store.transaction import Transaction


class NotInstalledError(Exception):
    """A retry refused: the task's version is no longer installed. `problem` says so, `fix` what to do."""

    def __init__(self, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.problem = problem
        self.fix = fix


@dataclass(frozen=True)
class TaskVersion:
    """A task's package and version, whether the registry holds and installs it, and the package's switched-on version."""

    package: str
    version: str
    is_registered: bool
    is_installed: bool
    live: str | None


def version_to_run(task: TaskVersion, *, on_switched_on_version: bool) -> str | None:
    """The version the retried task moves to, or None to keep its own; raises `NotInstalledError`."""
    if not task.is_registered or task.is_installed:
        return None
    named = f"{task.package} {task.version}"
    if not on_switched_on_version:
        raise NotInstalledError(
            f"{named} is no longer installed",
            f"Run it on the switched-on version (fcon retry <task> --on-switched-on-version), or install {named} again.",
        )
    if task.live is None:
        raise NotInstalledError(
            f"{named} is no longer installed, and {task.package} has no switched-on version",
            f"Install {named} again, or switch {task.package} on first.",
        )
    return task.live


_TASK_VERSION = """
    SELECT flow.package, task.package_version AS version, registered.id IS NOT NULL AS is_registered,
        registered.installed_at IS NOT NULL AS is_installed, live.version AS live
    FROM fcon.task AS task
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
    LEFT JOIN fcon.package AS package ON package.tenant_id = %(tenant_id)s AND package.name = flow.package
    LEFT JOIN fcon.published_version AS registered
        ON registered.tenant_id = %(tenant_id)s AND registered.package_id = package.id
            AND registered.version = task.package_version AND registered.state <> 'incomplete'
    LEFT JOIN fcon.package_state AS state ON state.tenant_id = %(tenant_id)s AND state.package_id = package.id
    LEFT JOIN fcon.published_version AS live ON live.tenant_id = %(tenant_id)s AND live.id = state.live_version_id
    WHERE task.tenant_id = %(tenant_id)s AND flow.tenant_id = %(tenant_id)s AND task.id = %(id)s
"""


def task_version(tx: Transaction, task_id: UUID) -> TaskVersion | None:
    """What `version_to_run` needs of the task `task_id`; None for a task the tenant does not have."""
    return tx.fetch_one(TaskVersion, _TASK_VERSION, {"id": task_id})
