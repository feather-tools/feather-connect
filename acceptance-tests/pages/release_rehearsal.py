"""A release made on this machine, with nothing of GitHub's: the releases scenarios.

The maintainer's code is a copy of this checkout's packages, setup and release script, in a git
repository of the scenario's own, whose merges and tags the scenario makes. A release runs the
steps `.github/workflows/publish.yml` runs, with the same commands (`scripts/release.py`), in the
same order: check, build, setup file, notes, then the package index. What GitHub does is played by
folders: a published release is `releases/<tag>/`, and the Pages site is `site/`, served on
127.0.0.1 as GitHub Pages serves it (plain files). The image is stood for by its digest; the
deployment scenarios run a real one (pages/standard_setup.py). So signing, the image registry and
Pages itself are not proved here: the workflow checks its own result, and a trial release is the proof.

A project finds the scenario's index in place of the published one, whose address `fcon new`
writes. Its other libraries come from the public index through a stand-in that notes each library
asked for, then sends uv on to the real one (`PublicIndex`).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import tomllib
import zipfile
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from support import stack

FLOW_LIBRARY, SERVER, COMMAND_LINE = "fcon-sdk", "fcon-server", "fcon-cli"
POSTGRES_CONNECTOR = "fcon-connector-postgres"
BUILT_IN_CONNECTORS = ("fcon-connector-duckdb", "fcon-connector-http", POSTGRES_CONNECTOR)
TEMPLATES = ("fcon-template-erp-materials-to-pos", "fcon-template-pos-sales-posting", "fcon-template-table-to-warehouse",
             "fcon-template-api-to-warehouse", "fcon-template-webhook-to-api",
             "fcon-template-currency-rates")
RELEASED = {FLOW_LIBRARY, SERVER, COMMAND_LINE, *BUILT_IN_CONNECTORS, *TEMPLATES}
OURS = "fcon"  # how each of the product's packages starts

PUBLISHED_INDEX = "https://feather-tools.github.io/feather-connect/simple/"  # what `fcon new` writes
PUBLIC_INDEX = "https://pypi.org/simple/"
COPIED = ("packages", "deploy", "scripts", "pyproject.toml", "uv.lock", ".python-version")
STEP_TIMEOUT_S = 180  # building or locking may download a library first

IS_AT = "%s is at %s"
ALREADY_PUBLISHED = "Version %s is already published"


def _run(command, folder, check=True, env=None):
    """Runs a command in `folder`: (exit code, everything it printed); with check, any code but 0 fails."""
    done = subprocess.run(  # noqa: S603 - our own commands
        command, cwd=str(folder), env=env, capture_output=True, timeout=STEP_TIMEOUT_S, check=False
    )
    said = (done.stdout + done.stderr).decode("utf-8", errors="replace")
    assert not check or done.returncode == 0, "`%s` failed (exit %d):\n%s" % (" ".join(command), done.returncode, said)
    return done.returncode, said


def release_step(checkout, *arguments, check=True):
    """`scripts/release.py <arguments>` of `checkout`, as the workflow runs it: (exit code, what it said)."""
    uv = shutil.which("uv") or "uv"
    return _run([uv, "run", "--no-project", "scripts/release.py", *arguments], checkout, check=check)


class _Quiet(SimpleHTTPRequestHandler):
    """The site's files, asked for afresh each time, with no line printed for each."""

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, format, *args):  # noqa: A002 - the standard library's signature
        pass


class _Served:
    """An HTTP server on a free port of 127.0.0.1, in a thread, until closed."""

    def __init__(self, handler):
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self.base = "http://127.0.0.1:%d" % self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class PublicIndex:
    """The public package index, as uv asks it: notes each library asked for, and sends uv on to the real one."""

    def __init__(self):
        self.asked = set()
        index = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the standard library's name
                library = self.path.removeprefix("/simple/").strip("/")
                index.asked.add(library)
                self.send_response(302)
                self.send_header("Location", "%s%s/" % (PUBLIC_INDEX, library))
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002 - the standard library's signature
                pass

        self._served = _Served(Handler)
        self.url = self._served.base + "/simple/"

    def close(self):
        self._served.close()


class ReleaseRehearsal:
    def __init__(self, world, project_commands):
        self.world = world
        self.project = project_commands  # the developer's project (pages/project_commands.py)
        self.folder = None
        self.refusal = None  # what the last refused release said
        self.site = None
        self.public_index = None
        self._merged = 0
        self.last_tag = None  # the last one published
        self._first_wheels = {}  # tag -> {file name: sha256}, as first released

    # -- the maintainer's code ---------------------------------------------------------

    @property
    def checkout(self):
        return self.folder / "code"

    @property
    def releases(self):
        return self.folder / "releases"

    def _git(self, *arguments):
        return _run(["git", *arguments], self.checkout)[1]

    def _start(self):
        """The code, copied and committed, the first time the scenario needs it."""
        if self.folder is not None:
            return
        self.folder = Path(tempfile.mkdtemp(prefix="fcon-release-"))
        self.releases.mkdir()
        tracked = subprocess.run(  # noqa: S603, S607 - git, by name
            ["git", "ls-files", "-z", *COPIED], cwd=str(stack.REPO_ROOT), capture_output=True, check=True
        ).stdout.decode("utf-8")
        for name in filter(None, tracked.split("\0")):
            target = self.checkout / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(stack.REPO_ROOT / name, target)
        self._git("init", "--quiet", "--initial-branch", "main")
        for setting in (("user.name", "The maintainer"), ("user.email", "maintainer@example.com"),
                        ("commit.gpgsign", "false"), ("core.autocrlf", "false")):  # fmt: skip
            self._git("config", *setting)
        self._git("add", "--all")
        self._git("commit", "--quiet", "--message", "the code")

    def code_version(self, version):
        """The code's version is `version` in every released package."""
        self._start()
        release_step(self.checkout, "set-version", version)
        self._git("add", "--all")
        self._git("commit", "--quiet", "--allow-empty", "--message", "Version %s" % version)

    def merge(self, title):
        """A pull request titled `title` is merged, as GitHub's merge queue merges one."""
        self._start()
        self._merged += 1
        branch = "change-%d" % self._merged
        self._git("switch", "--quiet", "--create", branch)
        self._git("commit", "--quiet", "--allow-empty", "--message", "the work")
        self._git("switch", "--quiet", "main")
        subject = "Merge pull request #%d from someone/%s" % (self._merged, branch)
        self._git("merge", "--quiet", "--no-ff", "--message", subject, "--message", title, branch)

    def merge_before_tag(self, title, tag):
        """`title` is merged, then the version raised and tagged `tag`."""
        self.merge(title)
        self.code_version(tag.removeprefix("v"))
        self._git("tag", tag)

    def other_code(self):
        """The code changes, its version not."""
        path = self.checkout / "packages" / FLOW_LIBRARY / "src" / "fcon_sdk" / "__init__.py"
        path.write_text(path.read_text(encoding="utf-8") + "\nSOMETHING_ELSE = True\n", encoding="utf-8")
        self._git("commit", "--quiet", "--all", "--message", "other code")

    # -- a release ----------------------------------------------------------------------

    def digest(self, tag):
        """The digest that stands for the image released as `tag`."""
        return "sha256:" + hashlib.sha256(tag.encode()).hexdigest()

    def release(self, tag):
        """The maintainer releases the code as `tag`: the workflow's steps; whether it was published."""
        self.world.screen.note("the maintainer releases the code with the tag %s" % tag)
        published = self.folder / "published.txt"
        published.write_text("".join("%s\n" % each.name for each in self.releases.iterdir()), encoding="utf-8")
        code, said = release_step(self.checkout, "check", tag, "--published", str(published), check=False)
        if code != 0:
            self.refusal = said
            self.world.screen.command("release.py check %s" % tag, said, code)
            return False
        if tag not in self._git("tag").split():
            self._git("tag", tag)
        made = self.folder / "made"
        breaking = self.folder / "breaking.txt"
        breaking.touch()
        release_step(self.checkout, "build", "--output", str(made))
        release_step(self.checkout, "setup", tag, "--digest", self.digest(tag), "--output", str(made))
        release_step(self.checkout, "notes", tag, "--digest", self.digest(tag), "--breaking", str(breaking),
                     "--published", str(published), "--output", str(made / "notes.md"))  # fmt: skip
        made.rename(self.releases / tag)
        self.last_tag = tag
        self._first_wheels[tag] = self._wheels(self.releases / tag)
        self._publish_site()
        return True

    def released(self, *versions):
        """Each of `versions` is released, in order."""
        for version in versions:
            self.code_version(version)
            assert self.release("v%s" % version), "version %s was refused: %s" % (version, self.refusal)

    def _publish_site(self):
        """The site made anew from every release's wheels, as pages.yml makes it."""
        wheels, site = self.folder / "wheels", self.folder / "site"
        for made_before in (wheels, site):
            shutil.rmtree(made_before, ignore_errors=True)
        wheels.mkdir()
        for wheel in self.releases.glob("*/*.whl"):
            shutil.copyfile(wheel, wheels / wheel.name)
        release_step(self.checkout, "index", "--wheels", str(wheels), "--output", str(site))
        if self.site is None:
            self.site = _Served(partial(_Quiet, directory=str(site)))

    @property
    def index(self):
        return self.site.base + "/simple/"

    @staticmethod
    def _wheels(folder):
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.glob("*.whl")}

    # -- what a release holds ---------------------------------------------------------------

    def holds_problem(self, version):
        """None when the release holds each released package at `version`, by what the package itself says."""
        found = {}
        for wheel in (self.releases / ("v%s" % version)).glob("*.whl"):
            with zipfile.ZipFile(wheel) as archive:
                name = next(each for each in archive.namelist() if each.endswith(".dist-info/METADATA"))
                fields = dict(re.findall(r"^(Name|Version): (.+)$", archive.read(name).decode("utf-8"), re.MULTILINE))
            found[fields["Name"]] = fields["Version"]
        expected = dict.fromkeys(RELEASED, version)
        return None if found == expected else "the release holds %r, not %r" % (found, expected)

    def refused_naming_problem(self, version):
        """None when the last release was refused, naming each package as still at `version`."""
        if self.refusal is None:
            return "the release was not refused"
        missing = [name for name in sorted(RELEASED) if IS_AT % (name, version) not in self.refusal]
        return "it does not name %s:\n%s" % (", ".join(missing), self.refusal) if missing else None

    def refused_as_published_problem(self, version):
        if self.refusal is not None and ALREADY_PUBLISHED % version in self.refusal:
            return None
        return "expected a refusal saying %r; got %r" % (ALREADY_PUBLISHED % version, self.refusal)

    def nothing_published_problem(self):
        found = sorted(each.name for each in self.releases.iterdir())
        return "published: %s" % found if found or self.site is not None else None

    def index_unchanged_problem(self):
        """None when the index gives every wheel first released, byte for byte."""
        given = {}
        for path in (self.folder / "site" / "simple").glob("*/*.whl"):
            given[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        first = {name: digest for wheels in self._first_wheels.values() for name, digest in wheels.items()}
        return None if given == first else "the index gives %r, first released were %r" % (given, first)

    def notes_problem(self, title, listed):
        """None when the last release's notes list the change `title`, or leave it out when not `listed`."""
        text = (self.releases / self.last_tag / "notes.md").read_text(encoding="utf-8")
        self.world.screen.note(text)
        return None if (("- %s (#" % title) in text) == listed else "the notes say:\n%s" % text

    # -- the developer's project ---------------------------------------------------------------

    def _pyproject(self):
        return self.project.folder / "pyproject.toml"

    def finds_the_index(self):
        """The project asks the scenario's index where it names the published one."""
        text = self._pyproject().read_text(encoding="utf-8")
        assert PUBLISHED_INDEX in text or self.index in text, "the project names no index of ours:\n%s" % text
        self._pyproject().write_text(text.replace(PUBLISHED_INDEX, self.index), encoding="utf-8")

    def project_asks_for(self, folder, *libraries):
        """A project started in `folder`, whose flows need `libraries` (such as "fcon-sdk==0.1.0")."""
        self.project.started_flow(folder, "orders-sync")
        text = self._pyproject().read_text(encoding="utf-8")
        line = 'dependencies = ["%s"]' % FLOW_LIBRARY
        assert line in text, "no %s in:\n%s" % (line, text)
        self._pyproject().write_text(text.replace(line, "dependencies = %s" % json.dumps(libraries)), encoding="utf-8")

    def _uv(self, *arguments):
        """`uv <arguments>` in the project, its public index the stand-in that notes what is asked."""
        self.finds_the_index()
        if self.public_index is None:
            self.public_index = PublicIndex()
        env = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
        env["UV_DEFAULT_INDEX"] = self.public_index.url
        env["NO_PROXY"] = ",".join(filter(None, [env.get("NO_PROXY"), "127.0.0.1"]))
        code, said = _run([shutil.which("uv") or "uv", *arguments], self.project.folder, check=False, env=env)
        self.world.screen.command("uv " + " ".join(arguments), said, code)
        assert code == 0, "`uv %s` failed:\n%s" % (" ".join(arguments), said)

    def lock(self):
        self._uv("lock")

    def add_library(self, library):
        self._uv("add", "--no-sync", library)

    def locked_problem(self, version, *libraries):
        """None when the lock fixes each of `libraries` at `version`, from the product's index."""
        lock = tomllib.loads((self.project.folder / "uv.lock").read_text(encoding="utf-8"))
        found = {each["name"]: (each["version"], each["source"].get("registry")) for each in lock["package"]}
        wrong = ["%s: %r" % (name, found.get(name)) for name in libraries if found.get(name) != (version, self.index)]
        return "expected %s from %s; the lock has %s" % (version, self.index, ", ".join(wrong)) if wrong else None

    def public_index_problem(self):
        """None when the public index was asked for libraries, and for none of the product's."""
        if not self.public_index.asked:
            return "the public index was asked for nothing, so this proves nothing"
        ours = sorted(name for name in self.public_index.asked if name.startswith(OURS))
        return "the public index was asked for %s" % ", ".join(ours) if ours else None

    def close(self):
        """The servers stop and the folders go (environment.py, after the scenario)."""
        for each in (self.site, self.public_index):
            if each is not None:
                each.close()
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)
