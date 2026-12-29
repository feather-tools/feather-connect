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

`fcon build` locks the project's libraries with uv, so before each build the
project is pointed at the developer's package index (pages/package_index.py),
which serves the flow library's placeholder and the libraries a scenario says
the project uses ("fast-sums 1.0", built for x86-64 only; "tidy-dates 2.1").
The package file it writes, `dist/<package>-<version>.fcon`, is a zip: its
manifest (`manifest.json`, with the catalog), its lock (`pylock.toml`) and, when
it carries its libraries, their wheels under `libraries/`.
Every code text and phrase the steps rely on lives here.
"""

import hashlib
import json
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

from pages.package_index import FAST_SUMS, FAST_SUMS_VERSION, FLOW_LIBRARY, DevelopersIndex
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
CHOOSE_ANOTHER_VERSION = "Choose a version of %s that has one"
NO_ARM_BUILD = "the library %s %s has no ready-made build for Linux on ARM processors"
CHECKSUM_SHOWN = "checksum %s"
BUNDLE_FLAG = "--bundle"

# newest-version-wins: the check's findings for a source that lists but can't fetch one record by its key (design
# decision 6 and 7): a pushed dataset compared on a schedule fails the check, a polled one read in full is warned of.
COMPARISON_WITHOUT_FETCH = "comparison-without-fetch"
FULL_READ_WITHOUT_FETCH = "full-read-without-fetch"
FETCH = "fetch"
# several-triggers (#207): what the check's refusal of a full comparison whose source can't list every record names,
# read in lower case.
COMPARISON_NEEDS_LIST = ("comparison", "list")
# The check's refusal of webhooks or a comparison on a dataset split other than by its key's hash, read in lower case:
# "webhooks and a comparison go on a dataset split by its key's hash only".
TRIGGERS_ON_SPLIT = ("webhooks and a comparison", "split by its key")

# The package file's members (design decision 1).
PACKAGE_FILE = "%s-%s.fcon"
MANIFEST, LOCK, LIBRARIES = "manifest.json", "pylock.toml", "libraries/"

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


# The flow's module as these scenarios write it: the orders of a shop that lists them but can't fetch one by its key,
# pushed as events and compared on a schedule, or polled in full.
_LISTING_FLOW = '''"""The flow orders-sync: the orders of a shop that lists them all but can't fetch one by its key."""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

SAMPLE = [{"id": 1, "status": "paid"}, {"id": 2, "status": "paid"}]


class ListingShop(fc.Source):
    """The shop: it lists every order it has, and has no fetch."""

    def read(self, ctx, pos, partition=None):
        """Every order, in one last block."""
        yield fc.Block(list(SAMPLE), last=True)

    def list_all(self, ctx):
        """Every order, in one last block."""
        yield fc.Block(list(SAMPLE), last=True)


records = fc.Dataset("orders", source=ListingShop(), key="id", change=%(change)s)
flow = fc.Flow("orders-sync", records, to=[MemoryDestination("orders-sync-destination")]%(schedule)s)
'''
# several-triggers (#207): orders polled by their change time and compared in full every night, from a shop that
# fetches an order by its key but can't list every order.
_POLLED_COMPARED_FLOW = '''"""The flow orders-sync: the orders of a shop, polled and compared every night; the shop can't list them all."""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

SAMPLE = [{"id": 1, "status": "paid", "changed_at": "2026-12-01T09:00:00+00:00"},
          {"id": 2, "status": "paid", "changed_at": "2026-12-01T10:00:00+00:00"}]


class PolledShop(fc.Source):
    """The shop: it gives the orders changed since a time and fetches one by its key, but can't list them all."""

    def read(self, ctx, pos, partition=None):
        """Every order, in one last block."""
        yield fc.Block(list(SAMPLE), cursor=SAMPLE[-1]["changed_at"], last=True)

    def fetch(self, ctx, keys):
        """The orders of those keys, in one last block."""
        yield fc.Block([record for record in SAMPLE if str(record["id"]) in keys], last=True)


records = fc.Dataset("orders", source=PolledShop(), key="id", change=fc.Cursor("changed_at"),
                     compare=fc.Compare(schedule="0 2 * * *"))
flow = fc.Flow("orders-sync", records, to=[MemoryDestination("orders-sync-destination")], schedule="every 1m")
'''
# several-triggers (#207): orders polled by their change time, split by the shop the order belongs to, which also take
# the shop's webhook.
_POLLED_BY_SHOP_PUSHED_FLOW = '''"""The flow orders-sync: the orders of a shop, polled and split by shop, which also take its webhook."""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

SAMPLE = [{"id": 1, "shop": 1, "status": "paid", "changed_at": "2026-12-01T09:00:00+00:00"},
          {"id": 2, "shop": 2, "status": "paid", "changed_at": "2026-12-01T10:00:00+00:00"}]


class PolledShop(fc.Source):
    """The shop: it gives the orders changed since a time and fetches one by its key."""

    def read(self, ctx, pos, partition=None):
        """Every order, in one last block."""
        yield fc.Block(list(SAMPLE), cursor=SAMPLE[-1]["changed_at"], last=True)

    def fetch(self, ctx, keys):
        """The orders of those keys, in one last block."""
        yield fc.Block([record for record in SAMPLE if str(record["id"]) in keys], last=True)


records = fc.Dataset("orders", source=PolledShop(), key="id", change=fc.Cursor("changed_at"),
                     partition=fc.ByValue("shop"), pushes=fc.Events())
flow = fc.Flow("orders-sync", records, to=[MemoryDestination("orders-sync-destination")], schedule="every 1m")
'''
_PUSHED = "fc.Events()"
_POLLED = "fc.Full()"
_NIGHTLY = ', schedule="0 3 * * *"'


class ProjectCommands:
    def __init__(self, world):
        self.world = world
        self.parent = None
        self.folder = None
        self.answer = None
        self.index = DevelopersIndex()  # where the project locks its libraries from
        self.uses = []  # the libraries the scenario added to the project, "name==version"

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

    def build(self, *flags):
        """`fcon build <flags>`, the project first pointed at the developer's package index."""
        self.index.lock_from_it(self.folder, self.uses)
        return self.fcon("build", *flags)

    def use_library(self, name, version):
        """The project uses the library `name` `version`, from the developer's package index."""
        self.uses.append("%s==%s" % (name, version))
        self.index.lock_from_it(self.folder, self.uses)

    def use_library_without_arm_build(self):
        self.use_library(FAST_SUMS, FAST_SUMS_VERSION)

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
        self._edit(FLOW_MODULE, "import FetchingMemorySource,", "import Faults, FetchingMemorySource,")
        self._edit(FLOW_MODULE, _DESTINATION,
                   'MemoryDestination("orders-sync-destination", Faults(refuse={%r: %r}))' % (str(record), reason))  # fmt: skip

    def destination_needs_secret(self):
        self._edit(FLOW_MODULE, "\nSAMPLE", _CRM + "\n\nSAMPLE")
        self._edit(FLOW_MODULE, _DESTINATION, 'Crm("orders-sync-destination")')

    def destination_needs_setting(self, setting):
        """The flow's destination needs `setting`, with no default in the code and no value in fcon.toml."""
        self._edit(FLOW_MODULE, "\nSAMPLE", _NEEDS_SETTING % setting + "\n\nSAMPLE")
        self._edit(FLOW_MODULE, _DESTINATION, 'Regional("orders-sync-destination")')

    def orders_listed_without_fetch(self, pushed):
        """The flow's orders come from a shop that lists them but can't fetch one by its key: pushed as events and
        compared on a schedule when `pushed`, else polled in full."""
        change, schedule = (_PUSHED, _NIGHTLY) if pushed else (_POLLED, "")
        (self.folder / FLOW_MODULE).write_text(_LISTING_FLOW % {"change": change, "schedule": schedule}, encoding="utf-8")

    def orders_polled_compared_without_list(self):
        """The flow's orders are polled and compared in full every night, from a shop that can't list every order."""
        (self.folder / FLOW_MODULE).write_text(_POLLED_COMPARED_FLOW, encoding="utf-8")

    def orders_polled_by_shop_pushed(self):
        """The flow's orders are polled, split by the shop the order belongs to, and take the shop's webhook."""
        (self.folder / FLOW_MODULE).write_text(_POLLED_BY_SHOP_PUSHED_FLOW, encoding="utf-8")

    def built_with_transform(self):
        """The dataset gets a transform, and the package is built once: the catalog the check compares with."""
        self._edit(FLOW_MODULE, _IMPORTS, "from dataclasses import replace\n\n" + _IMPORTS)
        with (self.folder / FLOW_MODULE).open("a", encoding="utf-8") as file:
            file.write(_TRANSFORM)
        answer = self.build()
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
        self.index.close()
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

    def says_words(self, *words):
        """Why the answer does not name every one of `words`, in any case, or has a traceback, if so."""
        output = self.answer.output.lower()
        missing = [word for word in words if word.lower() not in output]
        if missing or "Traceback" in self.answer.output:
            return "missing %r, or a traceback: %r" % (missing, self.answer)
        return None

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

    def package_file(self, package, version):
        """The path of the package file `fcon build` wrote for `package` `version`."""
        return self.folder / "dist" / (PACKAGE_FILE % (package, version))

    def catalog_flows(self, package, version):
        """The flows the package file's catalog lists (the catalog file's, for a build before the package file)."""
        packed = self.package_file(package, version)
        if packed.is_file():
            with zipfile.ZipFile(packed) as archive:
                catalog = json.loads(archive.read(MANIFEST))["catalog"]
        else:
            path = self.folder / "dist" / ("%s-%s.catalog.json" % (package, version))
            if not path.is_file():
                raise AssertionError("no %s and no %s: %r" % (packed.name, path.name, self.answer))
            catalog = json.loads(path.read_text(encoding="utf-8"))
        return [flow["name"] for flow in catalog["flows"]]

    def package_file_built(self, package, version):
        """Why the package file of `package` `version` was not built with its checksum shown, if it was not."""
        why = self.exited(FINE)
        if why:
            return why
        packed = self.package_file(package, version)
        if not packed.is_file():
            return "no dist/%s: %r" % (packed.name, self.answer)
        checksum = hashlib.sha256(packed.read_bytes()).hexdigest()
        return self.says(CHECKSUM_SHOWN % checksum)

    def carries_every_library(self, package, version):
        """Why the package file does not carry every library its lock pins, each wheel the lock's hash, if so.

        The flow library and the project itself stay out of the file: the contract covers the one, the
        file is the other."""
        why = self.exited(FINE)
        if why:
            return why
        with zipfile.ZipFile(self.package_file(package, version)) as archive:
            manifest = json.loads(archive.read(MANIFEST))
            lock = tomllib.loads(archive.read(LOCK).decode("utf-8"))
            carried = {name[len(LIBRARIES) :]: archive.read(name) for name in archive.namelist()
                       if name.startswith(LIBRARIES) and name != LIBRARIES}  # fmt: skip
        if manifest.get("bundled") is not True:
            return "the manifest does not say the file carries its libraries: %r" % manifest
        problems = []
        for library in lock.get("packages", []):
            if library.get("name") == FLOW_LIBRARY or "directory" in library:
                continue
            for each in library.get("wheels", []):
                filename = each.get("name") or each["url"].rsplit("/", 1)[-1]
                if not (filename.endswith("-any.whl") or "linux" in filename):
                    continue  # a build for another system: no Linux worker needs it
                data = carried.get(filename)
                if data is None or hashlib.sha256(data).hexdigest() != each["hashes"]["sha256"]:
                    problems.append("%s of %s %s" % (filename, library["name"], library["version"]))
        if problems:
            return "the file does not carry %s; it carries %r" % (", ".join(problems), sorted(carried))
        return None

    def nothing_built(self):
        dist = self.folder / "dist"
        built = sorted(each.name for each in dist.iterdir()) if dist.exists() else []
        return None if not built else "built %r: %r" % (built, self.answer)
