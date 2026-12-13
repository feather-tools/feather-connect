"""A developer's project and the project commands: the project-commands
scenarios.

The scenario's folder is made empty, of its own, named as the scenario says
("shop-flows"); `fcon new`, `check`, `run`, `test` and `build` run in it with
the workspace's Python (`uv run --project <repo> fcon ...`), the way a
developer runs them, with none of the developer's FCON_* settings. The edits a
scenario makes to the generated code (a key left out, a missing import, a
change stamp, a refusing destination, a destination needing a secret, a
failing test, a destination needing a setting, a dataset transform changed with
or without a new transform version) are made here, on the texts
`fcon new` writes. Each command's exit code, output and JSON answer are kept.
A server command (pages/server_commands.py) runs here too, given the
settings that name its environment, so its answer is read the same way.
Every code text and phrase the steps rely on lives here.
"""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from support import stack

FINE, FAILING, USED_WRONGLY = 0, 1, 2  # the project commands' exit codes (#49 point 7)
SECRET_VALUE = "value-of-crm-token-for-this-scenario"
FLOW_MODULE = "src/shop_flows/orders_sync.py"

# The phrases of the scenarios, as the commands say them.
NO_KEY = "the dataset %s has no key"
MODULE_MISSING = "the module %s is missing"
INSTALL_IT = "Install the package that gives %s"
STATE_THE_CONTRACT = "which contract of the flow library"
NEVER_A_SECRET = "Never write a secret's value in the project's settings"
LOCAL_FILE = "fcon.local.toml"
NO_DELETES = "a read by %s cannot see a record deleted at the source"
NO_VALUE = "the secret %s has no value"
NO_SUCH_FLOW = "the project has no flow %s"
TRANSFORM_UNVERSIONED = "the transform changed but its transform_version did not, so stored records are not made again"
TRANSFORM_UNVERSIONED_CODE = "[transform-changed-same-version]"

# The generated flow's texts the edits replace.
_WITH_KEY = '), key="id", change='
_WITHOUT_KEY = "), change="
_FULL = "change=fc.Full()"
_DESTINATION = 'MemoryDestination("orders-sync-destination")'
_IMPORTS = "import fcon_sdk as fc\n"

_CRM = '''

class CrmSettings(fc.Settings):
    """The destination's settings: a secret, by its name."""

    token: fc.Secret = fc.Secret("crm_token")


class Crm(MemoryDestination):
    """A destination that needs its secret to send."""

    settings = CrmSettings
'''

# A destination whose settings need a value the code gives no default.
_NEEDS_SETTING = '''

class RegionalSettings(fc.Settings):
    """The destination's settings: one with no default."""

    %s: str


class Regional(MemoryDestination):
    """A destination that needs its setting to send."""

    settings = RegionalSettings
'''

# The dataset transform the package is first built with, and what a later change makes it do.
_TRANSFORM = '''

@records.transform
def clean_name(change, ctx):
    """Each name is kept without the spaces around it."""
    return replace(change, record={**change.record, "name": change.record["name"].strip()})
'''
_TRANSFORM_DOES = 'change.record["name"].strip()'
_TRANSFORM_DOES_NOW = 'change.record["name"].strip().title()'

_FAILING_TEST = '''"""A test of the developer's own that fails."""

from shop_flows.orders_sync import SAMPLE


def %s():
    assert all("total" in record for record in SAMPLE)
'''


class Answer:
    """One command's exit code, its output, and its JSON answer when asked for."""

    def __init__(self, command, exit_code, out, err, timed_out):
        self.command = command
        self.exit_code = exit_code
        self.out = out
        self.err = err
        self.timed_out = timed_out

    @property
    def output(self):
        return self.out + self.err

    def json(self):
        try:
            return json.loads(self.out)
        except ValueError:
            raise AssertionError("not one JSON object: %r" % self) from None

    def __repr__(self):
        return "fcon %s: exit %s%s\n%s" % (self.command, self.exit_code, " (timed out)" if self.timed_out else "", self.output)


class ProjectCommands:
    def __init__(self, world):
        self.world = world
        self.parent = None
        self.folder = None
        self.answer = None

    # -- the folder and the commands ------------------------------------------

    def empty_folder(self, name):
        self.parent = Path(tempfile.mkdtemp(prefix="fcon-project-"))
        self.folder = self.parent / name
        self.folder.mkdir()

    def fcon(self, *arguments, settings=None):
        """`fcon <arguments>` in the scenario's folder (an empty one, when the scenario has none),
        with only the FCON_* `settings` given; its answer."""
        if self.folder is None:
            self.empty_folder("work")
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "fcon", *arguments]
        timed_out = False
        try:
            done = subprocess.run(  # noqa: S603 - our own uv, our own command
                command, cwd=str(self.folder), env=stack.fcon_environment(settings or {}), capture_output=True,
                timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
            code, out, err = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired as expired:
            timed_out, code, out, err = True, None, expired.stdout or b"", expired.stderr or b""

        def text(data):
            return data.decode("utf-8", errors="replace").replace("\r\n", "\n")

        self.answer = Answer(" ".join(arguments), code, text(out), text(err), timed_out)
        self.world.screen.command("fcon " + self.answer.command, self.answer.output, code)
        return self.answer

    def started_flow(self, folder, flow, git=False):
        self.empty_folder(folder)
        if git:
            subprocess.run(["git", "init", "-q"], cwd=str(self.folder), check=True)  # noqa: S603, S607
        answer = self.fcon("new", "flow", flow)
        assert answer.exit_code == FINE, answer

    # -- the edits a scenario makes --------------------------------------------

    def _edit(self, name, old, new):
        path = self.folder / name
        text = path.read_text(encoding="utf-8")
        assert old in text, "%s has no %r:\n%s" % (name, old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def leave_out_key(self):
        self._edit(FLOW_MODULE, _WITH_KEY, _WITHOUT_KEY)

    def import_missing(self, module):
        self._edit(FLOW_MODULE, _IMPORTS, "%simport %s\n" % (_IMPORTS, module))

    def changes_by(self, field):
        self._edit(FLOW_MODULE, _FULL, "change=fc.Cursor(%r)" % field)

    def destination_refuses(self, record, reason):
        self._edit(FLOW_MODULE, "import MemoryDestination,", "import Faults, MemoryDestination,")
        self._edit(FLOW_MODULE, _DESTINATION,
                   'MemoryDestination("orders-sync-destination", Faults(refuse={%r: %r}))' % (str(record), reason))  # fmt: skip

    def destination_needs_secret(self):
        self._edit(FLOW_MODULE, "\nSAMPLE", _CRM + "\n\nSAMPLE")
        self._edit(FLOW_MODULE, _DESTINATION, 'Crm("orders-sync-destination")')

    def destination_needs_setting(self, setting):
        """The flow's destination needs `setting`, with no default in the code and no value in fcon.toml."""
        self._edit(FLOW_MODULE, "\nSAMPLE", _NEEDS_SETTING % setting + "\n\nSAMPLE")
        self._edit(FLOW_MODULE, _DESTINATION, 'Regional("orders-sync-destination")')

    def built_with_transform(self):
        """The dataset gets a transform, and the package is built once: the catalog the check compares with."""
        self._edit(FLOW_MODULE, _IMPORTS, "from dataclasses import replace\n\n" + _IMPORTS)
        with (self.folder / FLOW_MODULE).open("a", encoding="utf-8") as file:
            file.write(_TRANSFORM)
        answer = self.fcon("build")
        assert answer.exit_code == FINE, answer

    def change_transform(self, raise_version):
        """The dataset's transform does something else; its transform version is raised when `raise_version`."""
        self._edit(FLOW_MODULE, _TRANSFORM_DOES, _TRANSFORM_DOES_NOW)
        if raise_version:
            self._edit(FLOW_MODULE, _FULL, _FULL + ", transform_version=2")

    def local_secret(self, name):
        (self.folder / LOCAL_FILE).write_text('[secrets]\n%s = "%s"\n' % (name, SECRET_VALUE), encoding="utf-8")

    def project_secret(self, name):
        with (self.folder / "fcon.toml").open("a", encoding="utf-8") as file:
            file.write('\n[secrets]\n%s = "%s"\n' % (name, SECRET_VALUE))

    def drop_contract(self):
        self._edit("fcon.toml", "contract = 1\n", "")

    def failing_test(self, name):
        (self.folder / "tests" / "test_totals.py").write_text(_FAILING_TEST % name, encoding="utf-8")

    def close(self):
        if self.parent is not None:
            shutil.rmtree(self.parent, ignore_errors=True)

    # -- what came back ---------------------------------------------------------

    def exited(self, code):
        if self.answer.exit_code != code:
            return "expected exit code %d: %r" % (code, self.answer)
        return None

    def says(self, *phrases):
        missing = [phrase for phrase in phrases if phrase not in self.answer.output]
        if missing:
            return "missing %r: %r" % (missing, self.answer)
        return None if "Traceback" not in self.answer.output else "a traceback: %r" % self.answer

    def no_transform_warning(self):
        """None when the answer has no warning that a transform changed without a new version."""
        said = [each for each in (TRANSFORM_UNVERSIONED, TRANSFORM_UNVERSIONED_CODE) if each in self.answer.output]
        return None if not said else "warned %r: %r" % (said, self.answer)

    def ignored_by_git(self, name):
        done = subprocess.run(["git", "check-ignore", "-q", name], cwd=str(self.folder))  # noqa: S603, S607
        return None if done.returncode == 0 else "git does not ignore %s" % name

    def findings(self):
        return self.answer.json()["findings"]

    def wheel_built(self, package, version):
        wheel = self.folder / "dist" / ("%s-%s-py3-none-any.whl" % (package.replace("-", "_"), version))
        return None if wheel.is_file() else "no %s: %r" % (wheel.name, self.answer)

    def catalog_flows(self, package, version):
        path = self.folder / "dist" / ("%s-%s.catalog.json" % (package, version))
        if not path.is_file():
            raise AssertionError("no %s: %r" % (path.name, self.answer))
        return [flow["name"] for flow in json.loads(path.read_text(encoding="utf-8"))["flows"]]

    def nothing_built(self):
        dist = self.folder / "dist"
        built = sorted(each.name for each in dist.iterdir()) if dist.exists() else []
        return None if not built else "built %r: %r" % (built, self.answer)
