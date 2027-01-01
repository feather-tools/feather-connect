"""The documentation site, as its maintainer builds it and as a reader reads it: the documentation-site scenarios.

Built with the two commands `.github/workflows/pages.yml` runs: `scripts/docs_site.py`, then Zensical from its own
project, `docs/site/`. The pages are then read as the files GitHub Pages serves, so what Pages itself does is not proved
here. The site is built once for the run, as no scenario changes it; the scenario of a broken link builds from a copy of
this checkout.

The commands a scenario compares with are this checkout's own `fcon` (pages/project_commands.py).
"""

import atexit
import functools
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup

from support import stack

GETTING_STARTED = "docs/site/pages/getting-started.md"
MISSING_GUIDE = "../../a-guide-that-is-not-there.md"
BUILD_TIMEOUT_S = 180  # the first build downloads the site's tool
NOT_COPIED = shutil.ignore_patterns(".git", ".venv", "node_modules", "build", "reports", ".extracted", "__pycache__",
                                    ".*_cache")  # fmt: skip


def _run(*command):
    """Runs a command of ours from the checkout: (exit code, everything it printed)."""
    done = subprocess.run(  # noqa: S603 - our own commands
        [shutil.which("uv") or "uv", "run", *command], cwd=str(stack.REPO_ROOT), capture_output=True,
        timeout=BUILD_TIMEOUT_S, check=False)  # fmt: skip
    return done.returncode, (done.stdout + done.stderr).decode("utf-8", errors="replace")


def _folder():
    """A new folder, removed when the run ends."""
    folder = Path(tempfile.mkdtemp(prefix="fcon-documentation-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


@functools.cache
def _built():
    """The site's folder, built from this checkout once for the run."""
    source = _folder() / "site"
    code, said = _run("scripts/docs_site.py", str(source))
    assert code == 0, said
    code, said = _run("--locked", "--project", "docs/site", "zensical", "build", "--strict", "--config-file",
                      str(source / "mkdocs.yml"))  # fmt: skip
    assert code == 0, said
    return source / "site"


class Documentation:
    def __init__(self):
        self.refusal = None
        self._copy = None

    def build(self):
        """The site of this checkout is built."""
        _built()

    @staticmethod
    def _page(address):
        return BeautifulSoup((_built() / address / "index.html").read_text(encoding="utf-8"), "html.parser")

    # -- what a reader sees ------------------------------------------------------------------

    def shown_code(self, file):
        """The code the getting started page shows for `file`, as its copy button gives it."""
        for block in self._page("getting-started").select("div.highlight"):
            title = block.select_one(".filename")
            if title is not None and title.get_text() == file:
                return block.select_one("pre").get_text()
        raise AssertionError("the getting started page shows no code for %s" % file)

    def shown_help(self, command):
        """The help the page of commands shows under `command`."""
        heading = self._page("reference/commands").find(id=command.replace(" ", "-"))
        assert heading is not None, "the page of commands has no %s" % command
        return heading.find_next("pre").get_text().strip()

    def listed(self, connector, heading):
        """The names in the table under `heading` on the connector's page, in order."""
        found = self._page("reference/connectors/%s" % connector).find(
            lambda tag: tag.name == "h3" and tag.get_text().startswith(heading))  # fmt: skip
        assert found is not None, "the %s connector's page has no %s" % (connector, heading)
        return [row.find("td").get_text() for row in found.find_next("table").select("tbody tr")]

    # -- a page that links to nothing ----------------------------------------------------------

    def link_to_nothing(self):
        """In a copy of this checkout, the getting started page links to a guide that isn't there."""
        self._copy = _folder() / "checkout"
        shutil.copytree(stack.REPO_ROOT, self._copy, ignore=NOT_COPIED, symlinks=True)
        with (self._copy / GETTING_STARTED).open("a", encoding="utf-8") as page:
            page.write("\nSee [the guide](%s).\n" % MISSING_GUIDE)

    def build_copy(self):
        """The maintainer builds the copy's site; what it said when it was refused."""
        code, said = _run("python", str(self._copy / "scripts/docs_site.py"), str(_folder() / "site"))
        self.refusal = said if code != 0 else None

    def refusal_problem(self):
        """None when the build was refused naming the page and the link."""
        if self.refusal is None:
            return "the site was built"
        missing = [each for each in (GETTING_STARTED, MISSING_GUIDE) if each not in self.refusal]
        return "the refusal doesn't name %s: %s" % (missing, self.refusal) if missing else None


def same_text(one, other):
    """Whether two texts say the same, whatever their spaces and line breaks."""
    return re.sub(r"\s+", " ", one).strip() == re.sub(r"\s+", " ", other).strip()
