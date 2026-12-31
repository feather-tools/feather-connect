"""Trying a flow on a hub of the developer's own: the dev-loop scenarios (issue 271).

The developer's hub is the environment "dev": a server of the scenario's own on this machine and its own
database (pages/server_commands.py), with a worker that hosts no package of its own
(pages/package_installing.py). The project is the project commands' ("shop-flows" with the flow
"orders-sync", whose source gives 3 sample orders), pointed at the developer's package index before
each try, as `fcon build` locks its libraries. The developer tries the flow with
`fcon dev <flow> --env <name> --json`, with the hub's address and an operator's token.

A "server on another machine" is a listener on this machine's network address, given as an https
address, so what would have been sent is seen. A "protected server" is the scenario's server started
with FCON_PROTECTED=on; what it was sent is read from its database. Every command, flag and phrase the
steps rely on lives here.
"""

import re
import tomllib

import psycopg
from pages import project_commands as pc
from pages import server_commands as sc

DEV, ENV_FLAG, JSON_FLAG = "dev", "--env", "--json"
HUB = "dev"  # the environment's name, which `fcon dev` takes when none is given
DESTINATION = "orders-sync-destination"  # the flow's one route, as `fcon new flow` names it
A_FOURTH_ORDER = '{"id": 4, "name": "fourth"}'
READ_AT, FIRST_READ, LATER_READ = "read_at", "2026-12-01T09:00:00+00:00", "2026-12-01T10:00:00+00:00"
_LEFT_OUT = ', fingerprint_exclude=("%s",)' % READ_AT  # the dataset's fields that make no change

# What the command says.
ONLY_THIS_MACHINE = "a flow is tried only on a server on this machine"
IS_PROTECTED = "%s is protected"

_SAMPLE = re.compile(r"^SAMPLE = \[.*?\]$", re.MULTILINE | re.DOTALL)
_SAMPLE_NAME = re.compile(r'("name": "\w+")\}')
_PUBLISHED = "SELECT count(*) FROM fcon.package WHERE name = %(package)s"


class DevLoop:
    """The developer's hub, the tries of a flow on it, and what each answered."""

    def __init__(self, world, project, server, installing):
        self.world = world
        self.project = project  # pages/project_commands.py: the developer's project and its commands
        self.server = server  # pages/server_commands.py: the hub, its tokens and settings
        self.installing = installing  # pages/package_installing.py: the hub's worker

    # -- the hub --------------------------------------------------------------------------

    def hub_running(self):
        """The developer's own hub: a server on this machine, not protected, and a worker."""
        self.installing.worker_running(HUB)
        self._token()

    def protected_server(self, environment):
        """A protected server on this machine, with an operator's token for the developer."""
        self.server.start(environment, protected=True)
        self._token()

    def another_machine(self, environment):
        """The environment's address is https on another machine, where a listener of the scenario's own waits."""
        self.server.on_another_machine(environment)
        variable = "FCON_ENV_%s_URL" % environment.upper()
        self.server.settings[variable] = self.server.settings[variable].replace("http://", "https://", 1)

    def _token(self):
        if not self.server.has_token():
            self.server.own_token("dev", sc.OPERATOR)

    # -- the developer --------------------------------------------------------------------

    def try_flow(self, flow, environment=HUB):
        """`fcon dev <flow> --env <environment> --json` in the project's folder."""
        self.project.index.lock_from_it(self.project.folder, self.project.uses)
        return self.project.fcon(DEV, flow, ENV_FLAG, environment, JSON_FLAG, settings=dict(self.server.settings))

    def hub_in_project_file(self):
        """The hub's address and token in the project's `.env`, where the command looks when the environment has none."""
        self.project.env_file(self.server.settings.pop(pc.HUB_ADDRESS), self.server.settings.pop(pc.HUB_TOKEN))

    def tried(self, flow, folder):
        """The flow started in a new project and tried once, well."""
        self.project.started_flow(folder, flow)
        self.try_flow(flow)
        problem = self.project.exited(pc.FINE)
        assert problem is None, problem

    def tried_with_read_times(self, flow, folder):
        """The flow started in a new project, each sample saying when it was read, a field its dataset leaves out
        of its fingerprint; then tried once, well."""
        self.project.started_flow(folder, flow)
        path = self.project.folder / pc.FLOW_MODULE
        text = _SAMPLE_NAME.sub(r'\1, "%s": "%s"}' % (READ_AT, FIRST_READ), path.read_text(encoding="utf-8"))
        assert text.count(FIRST_READ) == 3, text
        path.write_text(text.replace("change=fc.Full())", "change=fc.Full()%s)" % _LEFT_OUT, 1), encoding="utf-8")
        assert _LEFT_OUT in path.read_text(encoding="utf-8")
        self.try_flow(flow)
        problem = self.project.exited(pc.FINE)
        assert problem is None, problem

    def read_again_later(self):
        """Each sample says it was read an hour later; nothing else of it changes."""
        path = self.project.folder / pc.FLOW_MODULE
        path.write_text(path.read_text(encoding="utf-8").replace(FIRST_READ, LATER_READ), encoding="utf-8")

    def add_fourth_order(self):
        """The flow's source gives a fourth order from now on."""
        path = self.project.folder / pc.FLOW_MODULE
        text = path.read_text(encoding="utf-8")
        found = _SAMPLE.search(text)
        assert found, text
        path.write_text(text.replace(found[0], "%s, %s]" % (found[0].rstrip("]\n, "), A_FOURTH_ORDER)), encoding="utf-8")

    # -- what came back -------------------------------------------------------------------

    def read_and_received(self, read, new, unchanged, received):
        """Why the answer does not say these counts, and the destination's number received, if it does not."""
        problem = self.project.exited(pc.FINE)
        if problem:
            return problem
        answer = self.project.answer.json()
        counts = answer["counts"]
        [route] = answer["routes"]
        found = (counts["read"], counts["added"], counts["unchanged"], route["name"], route["received"])
        if found != (read, new, unchanged, DESTINATION, received):
            return "read, new, unchanged, route, received: %r" % (found,)
        return None

    def set_aside(self, record, reason):
        """Why the answer does not show the record set aside on the flow's route for that reason, if it does not."""
        problem = self.project.exited(pc.FINE)
        if problem:
            return problem
        [route] = self.project.answer.json()["routes"]
        found = [(each["key"], each["reason"]) for each in route["set_aside"]]
        return None if found == [(str(record), reason)] else "set aside: %r" % found

    def project_version(self):
        """The version the project's own pyproject.toml gives."""
        with (self.project.folder / "pyproject.toml").open("rb") as file:
            return tomllib.load(file)["project"]["version"]

    def refused(self, *phrases):
        """Why the try was not refused as a command used wrongly saying each phrase, if it was not."""
        return self.project.exited(pc.USED_WRONGLY) or self.project.says(*phrases)

    def nothing_sent(self):
        """Why something was sent to the other machine, if it was."""
        return self.server.nothing_sent()

    def not_published(self, package):
        """Why the scenario's server holds a version of the package, if it does."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            [(count,)] = connection.execute(_PUBLISHED, {"package": package}).fetchall()
        return None if count == 0 else "the server holds %s" % package
