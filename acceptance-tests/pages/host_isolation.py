"""Package hosts kept apart (host-isolation): a machine's pool of host users, the isolation
check, a worker refusing to start or started unisolated, how the list of workers says each
worker runs its hosts, the audit record of an unisolated start, and the dashboard's warning.

"A machine with a pool of host users that does not let the worker switch to them" is the
machine the suite runs on with FCON_HOST_USERS set as the image sets it: the suite runs as an
ordinary user, never root, so its worker can switch to no user: the check's step "root" fails
(on Windows or macOS, "Linux" does). The suite refuses to run these scenarios as root, where the
machine might let it. A developer's machine has no
FCON_HOST_USERS at all.

Workers start and are listed through the workers page object (pages/workers.py), on the
scenario's own database; the audit record is read there. The dashboard's warning is read on
the run's server, signed in as the run's administrator (an operator or above), after a live
worker running its hosts unisolated is added to the run's database through the product's own
functions (pages/run_monitoring.py), and stopped at the scenario's end.

The settings, the command's flag, and every text the steps rely on live here.
"""

import os

import psycopg

from pages.database_commands import Result
from support import stack

# The settings and the command.
POOL_SETTING = "FCON_HOST_USERS"  # the image's pool of host users: its size
POOL_SIZE = 2
UNISOLATED_SETTING = "FCON_HOSTS_UNISOLATED"
ON = "on"
TASKS_SETTING = "FCON_WORKER_TASKS"
CHECK = ["worker", "--check-isolation"]
REFUSED_EXIT = 2  # the error helper's exit code for a problem only a person can fix

# What the check and a refusing worker say.
NOT_ISOLATED = "Package hosts can't run isolated on this machine"
THE_STEP = 'the step "'  # followed by the step's name and what was found
WAY_OUT = "FCON_HOSTS_UNISOLATED=on"
AT_MOST = "Set FCON_WORKER_TASKS to %d or fewer."

# How the list of workers says a worker runs its hosts.
ISOLATED, UNISOLATED, DEVELOPMENT = "isolated", "unisolated", "development"

# The audit record of a worker's row added at its start, unisolated.
_AUDIT = "SELECT reason FROM fcon.audit WHERE table_name = 'fcon.worker' AND action = 'insert'"
UNISOLATED_REASON = "package hosts run unisolated (FCON_HOSTS_UNISOLATED)"

# The dashboard's warning, above every page's heading for an operator or above.
WARNING = "Package code is not isolated: it can read the worker's database password."


class HostIsolation:
    """The scenario's machine, its isolation check, and what workers and the dashboard say of isolation."""

    def __init__(self, world, workers, run_monitoring):
        self.world = world
        self.workers = workers
        self.run_monitoring = run_monitoring
        self.checked = None  # the latest isolation check's Result
        self._worker_id = None  # the run's live worker the scenario added, stopped at its end

    # -- the machine ---------------------------------------------------------------------------

    def _own_database(self):
        """The scenario's own database, upgraded, made unless it has one: its workers run there."""
        if self.world.scenario_database is None:
            self.world.own_database(upgraded=True)

    def pool_of(self, size):
        """A machine whose image holds a pool of `size` host users (FCON_HOST_USERS), its workers running as many tasks at once.

        More tasks at once than pool users is refused even unisolated, so a scenario asks for more in so many words.
        """
        self._own_database()
        self.workers.settings[POOL_SETTING] = str(size)
        self.workers.settings[TASKS_SETTING] = str(size)
        self.world.screen.note("%s=%d, as the image says; %s=%d" % (POOL_SETTING, size, TASKS_SETTING, size))

    def pool_not_switchable(self):
        """A machine with a pool of host users whose worker can switch to none: the suite's own, as an ordinary user."""
        geteuid = getattr(os, "geteuid", None)
        if geteuid is not None and geteuid() == 0:
            raise AssertionError(
                "the acceptance suite runs as an ordinary user: as root, this machine may let a worker switch users"
            )
        self.pool_of(POOL_SIZE)

    def developers_machine(self):
        """A machine with no pool of host users: FCON_HOST_USERS unset."""
        self._own_database()
        self.workers.settings.pop(POOL_SETTING, None)
        self.world.screen.note("no %s: a developer's machine" % POOL_SETTING)

    # -- the check ------------------------------------------------------------------------------

    def run_check(self):
        """`fcon worker --check-isolation` with the machine's settings: its Result."""
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(CHECK, self.workers.worker_settings()))
        self.checked = Result(" ".join(CHECK), code, out, err, timed_out)
        self.world.screen.command("fcon " + self.checked.command, out + err, code)
        return self.checked

    def check_says_not_isolated(self):
        """Why the check did not end saying hosts can't run isolated here, naming the step, if it did not."""
        said = self.checked.output + self.checked.errors
        if self.checked.exit_code != REFUSED_EXIT or NOT_ISOLATED not in said or THE_STEP not in said:
            return "the check did not refuse naming a step: %r" % (self.checked,)
        return None

    def check_says_way_out(self):
        """Why the check did not say how to run hosts unisolated on purpose, if it did not."""
        said = self.checked.output + self.checked.errors
        return None if WAY_OUT in said else "the check never said %r: %r" % (WAY_OUT, self.checked)

    # -- workers --------------------------------------------------------------------------------

    def start_worker(self, tasks=None, unisolated=False):
        """`fcon worker` on this machine, hosting nothing, with `tasks` at once and its hosts unisolated when asked."""
        if tasks is not None:
            self.workers.settings[TASKS_SETTING] = str(tasks)
        if unisolated:
            self.workers.settings[UNISOLATED_SETTING] = ON
        self.workers.start()

    def worker_says(self, *texts):
        """Why the latest worker did not say each of `texts` (and with no traceback), if it did not."""
        output = self.workers.output()
        missing = [text for text in texts if text not in output]
        if missing or "Traceback" in output:
            return "missing %r (or a traceback) in what the worker printed:\n%s" % (missing, output)
        return None

    def refused_naming_step(self):
        """Why the latest worker did not refuse to start, naming the step that failed, if it did not."""
        return self.workers.did_not_start() or self.worker_says(NOT_ISOLATED, THE_STEP)

    def says_way_out(self):
        """Why the latest worker did not say how to run its hosts unisolated on purpose, if it did not."""
        return self.worker_says(WAY_OUT)

    def refused_for_tasks(self, most):
        """Why the latest worker did not refuse to start, saying it can run at most `most` tasks at once, if it did not."""
        return self.workers.did_not_start() or self.worker_says(AT_MOST % most)

    def listed_running_hosts(self, isolation):
        """Why the list of workers does not come to show one live worker running its hosts as `isolation` says."""
        return self.workers.shows_one_worker_running_hosts(isolation)

    def audited_unisolated(self):
        """Why the audit log of the scenario's database holds no record of a worker started unisolated, if it holds none."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            reasons = [row[0] for row in connection.execute(_AUDIT).fetchall()]
        return None if UNISOLATED_REASON in reasons else "the workers' audit records give the reasons %r" % reasons

    # -- the dashboard -----------------------------------------------------------------------------

    def worker_running_unisolated(self):
        """A live worker on the run's database running its package hosts unisolated, stopped at the scenario's end."""
        self._worker_id = self.run_monitoring.worker_running_hosts(UNISOLATED)
        self.world.screen.note("a worker runs its package hosts unisolated (%s=%s)" % (UNISOLATED_SETTING, ON))

    def open_overview(self):
        """The overview, as the run's administrator sees it."""
        self.run_monitoring.open_overview()

    def page_warns(self):
        """Why the page shown does not warn that package code is not isolated, if it does not."""
        page = self.run_monitoring.page
        shown = page.get_by_role("alert").filter(has_text=WARNING)
        if shown.count() != 1:
            alerts = page.get_by_role("alert").all_inner_texts()
            return "the page's alerts are %r, not the warning %r" % (alerts, WARNING)
        return None

    def close(self):
        """The run's worker the scenario added, stopped."""
        if self._worker_id is not None:
            self.run_monitoring.stop_worker(self._worker_id)
            self._worker_id = None
