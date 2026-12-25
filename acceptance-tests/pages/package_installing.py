"""Installing, withdrawing and uninstalling package versions: the package-install
scenarios (task 1.1).

The developer's versions are built and published as the package-registry
scenarios do (pages/package_publishing.py): the project "shop-flows" with the
flow "orders-sync" and the library "tidy-dates 2.1", each version built with
`fcon build` and published with `fcon publish`. A version "whose code fails
when it is imported" or "ends its own process when it is imported" is that
build with its wheel's flow module changed inside the package file before it
is published, since `fcon build` imports the code and would refuse it: a
line raising an error, or one killing its own process.

A worker of the environment is `fcon worker` with no package of its own
(pages/workers.py), its cache of environments in the scenario's folder
(FCON_WORKER_CACHE), started before the install and waited for until the
environment's database lists it. An operator runs `fcon install`, `fcon
withdraw` and `fcon uninstall` through the project commands' page object, with
the environment's address and an operator's token (a publishing token, when the
scenario gave one); `fcon publish --install` publishes and installs in one
step. A run that has not finished is queued with its plan task through
support/engine_work.py (`queue-run`), as the scheduler will.

What the catalog holds is read from the environment's database
(`fcon.catalog_entry`, `fcon.package_version`, `fcon.operator_setting`); the
audit log as pages/audit_log.py reads it. Every command, flag and phrase the
steps rely on lives here.
"""

import io
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

import psycopg
from pages import package_publishing as pp
from pages import project_commands as pc

INSTALL, WITHDRAW, UNINSTALL = "install", "withdraw", "uninstall"
ENV_FLAG, REASON_FLAG, INSTALL_FLAG = "--env", "--reason", "--install"
CACHE_SETTING = "FCON_WORKER_CACHE"
FLOW_MODULE_IN_WHEEL = "shop_flows/orders_sync.py"
FAILS_ON_IMPORT = '\n\nraise RuntimeError("the shop\'s flow is broken")\n'
ERROR_SAID = "the shop's flow is broken"
ENDS_ITS_PROCESS = "\n\nimport os, signal\n\nos.kill(os.getpid(), signal.SIGKILL)\n"
WORKER_STARTS_WITHIN_S = 60

# What the commands say.
INSTALLED = "installed %s %s"
ALREADY_INSTALLED = "%s %s is already installed"
WAITING = "installing %s %s: waiting for a worker"
CHOSE = "chose %s %s, the newest not withdrawn, checksum %s, published by "
LOAD_REFUSED = "[install-load]"
CRASHED_THREE_TIMES = "crashed 3 times"
WITHDRAWN = "%s %s is withdrawn"
PUBLISH_A_NEW_VERSION = "Publish a new version"
NEEDS_A_REASON = "%s needs a reason for every change"
UNINSTALLED = "uninstalled %s %s"
IN_USE = "unfinished work uses %s %s"
WAIT_OR_CANCEL = "Wait for its runs to end, or cancel them"
NEEDS_AN_OPERATOR = "needs an operator"

_LIVE_WORKERS = "SELECT count(*) FROM fcon.worker WHERE stopped_at IS NULL"
_FLOW = """
    SELECT entry.is_in_code, coalesce(setting.value, 'off') AS switch, version.version
    FROM fcon.catalog_entry AS entry
    JOIN fcon.package_version AS version ON version.tenant_id = entry.tenant_id AND version.id = entry.package_version_id
    LEFT JOIN fcon.operator_setting AS setting
        ON setting.tenant_id = entry.tenant_id AND setting.entry_id = entry.id AND setting.setting = 'on'
    WHERE entry.kind = 'flow' AND entry.name = %(name)s
"""
_RECORDED = "SELECT count(*) FROM fcon.package_version WHERE package = %(package)s AND version = %(version)s"
_INSTALL_AUDITED = """
    SELECT count(*) FROM fcon.audit
    WHERE table_name = 'fcon.published_version' AND action = 'update' AND after ->> 'state' = 'installing'
        AND after ->> 'version' = %(version)s AND after ->> 'checksum' = %(checksum)s
"""


def _with_module_changed(path, added):
    """The package file at `path` rewritten in place, its own wheel's flow module ending with `added`; the
    libraries it carries stay as they are, since the lock gives their hashes."""
    with zipfile.ZipFile(path) as source:
        members = [(member, source.read(member)) for member in source.infolist()]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as copy:
        for member, data in members:
            if member.filename.endswith(".whl") and not member.filename.startswith(pc.LIBRARIES):
                data = _wheel_with_module_changed(data, added)
            copy.writestr(member, data)


def _wheel_with_module_changed(wheel, added):
    """The wheel's bytes with its flow module ending with `added`."""
    changed = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(wheel)) as source, zipfile.ZipFile(changed, "w", zipfile.ZIP_DEFLATED) as copy:
        for member in source.infolist():
            data = source.read(member)
            if member.filename == FLOW_MODULE_IN_WHEEL:
                data += added.encode("utf-8")
            copy.writestr(member, data)
    return changed.getvalue()


class PackageInstalling:
    """The operator's installs, withdrawals and uninstalls, the environment's worker, and what the catalog holds."""

    def __init__(self, world, publishing, workers, audit_log):
        self.world = world
        self.publishing = publishing  # pages/package_publishing.py: the versions built and published
        self.workers = workers  # pages/workers.py: the environment's worker
        self.audit_log = audit_log
        self.answer = None  # the latest command's
        self._cache = None  # the worker's cache of environments, a folder of the scenario's own
        self.checksums = {}  # "shop-flows 1.3" -> the checksum of the file published
        self.runs = {}  # flow -> the id of its run that has not finished

    # -- the developer's versions -------------------------------------------------

    def published(self, environment, *package_versions, protected=False):
        """Each version built with "tidy-dates 2.1" and published to the environment."""
        self.publishing.environment(environment, protected)
        for package_version in package_versions:
            self.publishing.publish(environment, package_version)
            problem = self.publishing.published()
            assert problem is None, problem
            self.checksums[package_version] = pp.checksum_of(self.publishing.file)

    def built_changed(self, package_version, added, bundle=False):
        """The version built (carrying its libraries when `bundle`), its flow module ending with `added` in the
        package file."""
        self.publishing.build(package_version, libraries=[pp.LIBRARY], bundle=bundle)
        _with_module_changed(self.publishing.file, added)
        self.world.screen.note("the package file's flow module changed after the build")

    def published_changed(self, environment, package_version, added):
        """The version built, its flow module ending with `added` in the package file, then published."""
        self.built_changed(package_version, added)
        self.publishing.publish(environment)
        problem = self.publishing.published()
        assert problem is None, problem
        self.checksums[package_version] = pp.checksum_of(self.publishing.file)

    def checksum_of(self, package_version):
        """The checksum of the version's file, as it was published."""
        return self.checksums[package_version]

    # -- the environment's worker ----------------------------------------------------

    def _count(self, query, **params):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, params).fetchone()[0]

    def worker_running(self, environment):
        """A worker with no package of its own, its cache in the scenario's folder, listed by the database.

        One already running is the one (package-switch's steps ask for it more than once).
        """
        self.publishing.environment(environment)
        if self.workers.is_running():
            return
        if self._cache is None:
            self._cache = Path(tempfile.mkdtemp(prefix="fcon-environments-"))
        self.workers.settings[CACHE_SETTING] = str(self._cache)
        self.workers.start_versions()
        deadline = time.monotonic() + WORKER_STARTS_WITHIN_S
        while self._count(_LIVE_WORKERS) == 0:
            assert time.monotonic() < deadline, "no worker listed: %s" % self.workers.output()
            time.sleep(0.2)

    def _stop_worker(self):
        """The scenario's worker asked to stop, and waited for, when it runs."""
        if not self.workers.is_running():
            return
        self.workers.ask_to_stop()
        deadline = time.monotonic() + WORKER_STARTS_WITHIN_S
        while self.workers.is_running():
            assert time.monotonic() < deadline, "the worker did not stop: %s" % self.workers.output()
            time.sleep(0.2)

    def no_worker(self, environment):
        """The environment, and no worker of it: the scenario's stopped when one runs (package-switch)."""
        self.publishing.environment(environment)
        self._stop_worker()
        assert self._count(_LIVE_WORKERS) == 0, "a worker is running"

    # -- the operator's commands -------------------------------------------------------

    def _fcon(self, *arguments):
        """`fcon <arguments>` with the environment's address and the token in use (an operator's, when none)."""
        server = self.publishing.server
        if not server.has_token():
            server.own_token("operator", "operator")
        self.answer = self.publishing.project.fcon(*arguments, settings=dict(server.settings))
        return self.answer

    def install(self, environment, package_version):
        """`fcon install <package> <version> --env <environment>`."""
        return self._fcon(INSTALL, *pp.split(package_version), ENV_FLAG, environment)

    def install_newest(self, environment, package):
        """`fcon install <package> --env <environment>`, naming no version."""
        return self._fcon(INSTALL, package, ENV_FLAG, environment)

    def withdraw(self, environment, package_version, reason=None):
        """`fcon withdraw <package> <version> --env <environment>`, with `--reason` when given."""
        return self._fcon(WITHDRAW, *pp.split(package_version), ENV_FLAG, environment,
                          *([REASON_FLAG, reason] if reason else []))  # fmt: skip

    def uninstall(self, environment, package_version):
        """`fcon uninstall <package> <version> --env <environment>`."""
        return self._fcon(UNINSTALL, *pp.split(package_version), ENV_FLAG, environment)

    def publish_and_install(self, environment, package_version):
        """`fcon publish <file> --install --env <environment>` of the version, built with "tidy-dates 2.1"."""
        self.publishing.build(package_version, libraries=[pp.LIBRARY])
        self.publishing.environment(environment)
        self._fcon(pp.PUBLISH, str(self.publishing.file), INSTALL_FLAG, ENV_FLAG, environment)
        self.publishing.answer = self.answer  # so the registry's steps read the publish's answer
        return self.answer

    def unfinished_run(self, flow, package_version):
        """A run of the flow, started by hand and queued, with its plan task on the version, once the worker has
        stopped, so nothing takes it."""
        self._stop_worker()
        package, version = pp.split(package_version)
        local = flow.split(".", 1)[1]
        run = self.workers.engine_work("queue-run", {"package": package, "flow": local, "version": version})
        self.runs[flow] = run["run_id"]
        self.world.screen.note("a run of %s waiting on %s (run %s)" % (flow, package_version, run["run_id"]))

    # -- what came back -----------------------------------------------------------------

    def _ended(self, code, *phrases):
        """Why the latest command did not exit with `code`, saying each phrase, if it did not."""
        answer = self.answer
        missing = [phrase for phrase in phrases if phrase not in answer.output]
        if answer.exit_code != code or missing or "Traceback" in answer.output:
            return "expected exit %d saying %r: %r" % (code, missing, answer)
        return None

    def says(self, *phrases):
        return self._ended(pc.FINE, *phrases)

    def refused(self, *phrases):
        return self._ended(pp.REFUSED, *phrases)

    def installed(self, package_version):
        return self.says(INSTALLED % pp.split(package_version))

    def chose(self, package_version):
        """Why the answer does not say it chose the version, with its checksum and publisher, if it does not."""
        package, version = pp.split(package_version)
        return self.says(CHOSE % (package, version, self.checksum_of(package_version)))

    def audited_install(self, package_version):
        """Why the audit log holds no install of the version with its checksum, if it holds none."""
        _, version = pp.split(package_version)
        found = self._count(_INSTALL_AUDITED, version=version, checksum=self.checksum_of(package_version))
        return None if found else "no install of %s with its checksum is in the audit log" % package_version

    def lists_flow_off(self, flow, package_version=None):
        """Why the catalog does not hold the flow switched off (at the version), if it does not.

        An installed version's flows are kept in the catalog; they come into the code once a switch
        to the version takes effect (package-switch, design decision 4), so this does not ask that.
        """
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            rows = connection.execute(_FLOW, {"name": flow}).fetchall()
        wanted_version = None if package_version is None else pp.split(package_version)[1]
        if len(rows) != 1 or rows[0][1] != "off":
            return "the catalog holds the flow %s as %r" % (flow, rows)
        if wanted_version is not None and rows[0][2] != wanted_version:
            return "the flow %s is at version %s, not %s" % (flow, rows[0][2], wanted_version)
        return None

    def lacks(self, package_version):
        package, version = pp.split(package_version)
        found = self._count(_RECORDED, package=package, version=version)
        return None if found == 0 else "the catalog records %s" % package_version

    def close(self):
        """The worker's cache of environments removed; the worker itself is pages/workers.py's to stop."""
        if self._cache is not None:
            shutil.rmtree(self._cache, ignore_errors=True)
