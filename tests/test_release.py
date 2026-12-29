"""Tests of `scripts/release.py`: a release's version, notes, setup file and package index (#235, ADR 0062).

No test builds a package or reaches the network: the command runner is passed in, git runs on a
repository of the test's own, and a published index is a folder served on 127.0.0.1.
"""

import hashlib
import re
import subprocess
import threading
import tomllib
import zipfile
from collections.abc import Iterator, Sequence
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import release

CHECKOUT = Path(__file__).parents[1]
# In the workspace but never released: they move to a private repository (#243), and a published version stays public.
HELD_BACK = {"fcon-connector-sap-s4-cpi", "fcon-template-sap-product-feed"}
DIGEST = "sha256:" + "ab" * 32


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction]
    """The tests' own server is asked directly, whatever proxy the machine uses."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def workspace(root: Path, version: str = "0.1.0") -> Path:
    """A checkout holding the pyproject.toml of each released package, all at `version`."""
    for name in release.RELEASED:
        folder = release.package_folder(root, name)
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "{version}"\n', encoding="utf-8")
    return root


class Runner:
    """Stands in for subprocess.run: keeps each command, and fails when `fails`."""

    def __init__(self, fails: bool = False):
        self.commands: list[list[str]] = []
        self.fails = fails

    def __call__(self, command: Sequence[str], *, cwd: Path, check: bool) -> object:
        self.commands.append(list(command))
        if self.fails:
            raise subprocess.CalledProcessError(1, command)
        return None


# --- what is released ---------------------------------------------------------------------------


def test_every_package_of_the_workspace_is_released_or_held_back():
    globs = tomllib.loads((CHECKOUT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["uv"]["workspace"]
    members = {path.parent.name for each in globs["members"] for path in CHECKOUT.glob(f"{each}/pyproject.toml")}

    assert members == {*release.RELEASED, *HELD_BACK}


def test_a_new_project_takes_every_released_package_from_the_index():
    skeleton = CHECKOUT / "packages/fcon-cli/src/fcon_cli/project/skeleton/pyproject.toml.tmpl"
    uv = tomllib.loads(skeleton.read_text(encoding="utf-8"))["tool"]["uv"]

    assert uv["index"] == [{"name": "feather-connect", "url": release.PACKAGE_INDEX, "explicit": True}]
    assert uv["sources"] == {name: {"index": "feather-connect"} for name in (*release.PRODUCT, *release.CONNECTORS)}


def test_a_released_template_is_found_under_packages_templates(tmp_path: Path):
    folder = release.package_folder(tmp_path, "fcon-template-erp-materials-to-pos")

    assert folder == tmp_path / "packages" / "templates" / "fcon-template-erp-materials-to-pos"


def test_the_released_packages_have_one_version_and_name_each_other_at_it():
    versions = set(release.package_versions(CHECKOUT).values())
    assert len(versions) == 1
    version = versions.pop()

    for name in release.RELEASED:
        text = (release.package_folder(CHECKOUT, name) / "pyproject.toml").read_text(encoding="utf-8")
        assert release.with_version(text, version, name in release.PRODUCT) == text


# --- the version ---------------------------------------------------------------------------------


@pytest.mark.parametrize("tag", ["0.1.0", "v0.1", "v0.1.0-rc1", "v01.0.0", "v0.1.0rc0", "v0.1.0.dev1", "version"])
def test_a_tag_that_names_no_version_is_refused(tag: str):
    with pytest.raises(release.ReleaseError, match="names no version"):
        release.version_of(tag)


def test_a_version_is_set_in_every_package_and_in_the_lock(tmp_path: Path):
    runner = Runner()

    assert release.main(["--root", str(workspace(tmp_path)), "set-version", "0.2.0"], run=runner) == 0

    assert set(release.package_versions(tmp_path).values()) == {"0.2.0"}
    assert runner.commands == [["uv", "lock"]]


@pytest.mark.parametrize(
    ("is_product", "before", "after"),
    [
        (True, '    "fcon-sdk",', '    "fcon-sdk==0.2.0",'),
        (True, '    "fcon-server==0.1.0",', '    "fcon-server==0.2.0",'),
        (False, 'dependencies = ["fcon-sdk>=0.1.0"]', 'dependencies = ["fcon-sdk>=0.2.0"]'),
        (False, 'name = "fcon-sdk"', 'name = "fcon-sdk"'),
        (False, '    "psycopg>=3.3.9",', '    "psycopg>=3.3.9",'),
        (False, 'known_first_party = ["fcon_sdk"]', 'known_first_party = ["fcon_sdk"]'),
    ],
)
def test_the_products_packages_are_named_at_the_version(is_product: bool, before: str, after: str):
    assert release.with_version(before, "0.2.0", is_product) == after


def test_a_word_that_is_no_version_is_not_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert release.main(["--root", str(workspace(tmp_path)), "set-version", "next"], run=Runner()) == 2

    assert "next is not a version" in capsys.readouterr().err
    assert set(release.package_versions(tmp_path).values()) == {"0.1.0"}


def test_a_tag_of_the_codes_version_can_be_released(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    published = tmp_path / "published.txt"
    published.write_text("v0.0.9\n", encoding="utf-8")

    assert release.main(["--root", str(workspace(tmp_path)), "check", "v0.1.0", "--published", str(published)]) == 0

    assert "every package is at 0.1.0" in capsys.readouterr().out


def test_a_tag_of_another_version_is_refused_naming_each_package(tmp_path: Path):
    with pytest.raises(release.ReleaseError) as refused:
        release.check(workspace(tmp_path), "v0.2.0", [])

    assert all(f"{name} is at 0.1.0" in str(refused.value) for name in release.RELEASED)
    assert "set-version 0.2.0" in str(refused.value)


def test_a_published_version_is_refused(tmp_path: Path):
    with pytest.raises(release.ReleaseError, match=r"0\.1\.0 is already published"):
        release.check(workspace(tmp_path), "v0.1.0", ["v0.1.0"])


# --- the notes -----------------------------------------------------------------------------------


@pytest.fixture
def history(tmp_path: Path) -> Path:
    """A repository whose main has the release v0.1.0, then the changes 2 and 3, tagged v0.2.0, then 4."""

    def git(*arguments: str) -> None:
        subprocess.run(["git", *arguments], cwd=tmp_path, check=True, capture_output=True)  # noqa: S607  # git, by name

    def merge(number: int, title: str) -> None:
        git("switch", "--quiet", "--create", f"change-{number}")
        git("commit", "--quiet", "--allow-empty", "--message", f"work on {number}")
        git("switch", "--quiet", "main")
        message = f"Merge pull request #{number} from someone/change-{number}"
        git("merge", "--quiet", "--no-ff", "--message", f"{message}\n\n{title}".strip(), f"change-{number}")

    git("init", "--quiet", "--initial-branch", "main")
    git("config", "user.name", "Someone")
    git("config", "user.email", "someone@example.com")
    git("config", "commit.gpgsign", "false")
    git("commit", "--quiet", "--allow-empty", "--message", "start")
    merge(1, "The first change")
    git("tag", "v0.1.0rc1")
    git("tag", "v0.1.0")
    git("tag", "vnext")
    merge(2, "Orders can be synced by their number")
    git("tag", "v0.2.0rc1")
    git("commit", "--quiet", "--allow-empty", "--message", "pushed without a pull request")
    git("switch", "--quiet", "--create", "side")
    git("commit", "--quiet", "--allow-empty", "--message", "side work")
    git("switch", "--quiet", "main")
    git("merge", "--quiet", "--no-ff", "--message", "Merge branch side", "side")
    merge(3, "")
    git("tag", "v0.2.0")
    merge(4, "Orders can be paused")
    return tmp_path


PUBLISHED = frozenset({"v0.1.0rc1", "v0.1.0", "v0.2.0rc1"})


def test_the_changes_are_those_merged_between_the_last_normal_release_and_the_tag(history: Path):
    assert release.changes(history, "v0.2.0", PUBLISHED) == [
        release.Change(2, "Orders can be synced by their number"),
        release.Change(3, "Merge pull request #3 from someone/change-3"),
    ]


def test_a_trial_is_no_release_to_count_from(history: Path):
    assert release.previous_release(history, "v0.1.0", PUBLISHED) is None
    assert release.changes(history, "v0.1.0", PUBLISHED) is None


def test_a_tag_whose_release_failed_is_passed_over(history: Path):
    # v0.2.0 failed and was never published, so v0.2.1 counts from v0.1.0, the last one out.
    subprocess.run(["git", "tag", "v0.2.1"], cwd=history, check=True, capture_output=True)  # noqa: S607  # git, by name

    assert release.previous_release(history, "v0.2.1", PUBLISHED) == "v0.1.0"
    assert [each.number for each in release.changes(history, "v0.2.1", PUBLISHED) or []] == [2, 3, 4]


def test_the_notes_command_writes_the_changes_with_the_breaking_ones_first(history: Path):
    breaking = history / "breaking.txt"
    breaking.write_text("3\n77\n", encoding="utf-8")
    output = history / "notes.md"
    published = history / "published.txt"
    published.write_text("\n".join(PUBLISHED), encoding="utf-8")
    arguments = ["notes", "v0.2.0", "--digest", DIGEST, "--breaking", str(breaking), "--published", str(published)]
    arguments += ["--output", str(output)]

    assert release.main(["--root", str(history), *arguments]) == 0

    text = output.read_text(encoding="utf-8")
    assert text.index("## Breaking changes") < text.index("(#3)") < text.index("## Changes") < text.index("(#2)")
    assert "Orders can be paused" not in text
    assert f"ghcr.io/feather-tools/fcon@{DIGEST}" in text
    assert "feather-connect-0.2.0-setup.zip" in text
    assert "/blob/v0.2.0/docs/deploy.md" in text


def test_the_first_releases_notes_say_so():
    assert release.notes("0.1.0", DIGEST, None, frozenset()).startswith("The first release.\n")


def test_notes_with_no_change_say_so():
    assert release.notes("0.1.1", DIGEST, [], frozenset()).startswith("No change since the last release.\n")


def test_a_tag_that_does_not_exist_is_a_problem_reported(history: Path, capsys: pytest.CaptureFixture[str]):
    empty = history / "none.txt"
    empty.touch()
    arguments = ["notes", "v9.0.0", "--digest", DIGEST, "--breaking", str(empty), "--published", str(empty)]
    arguments += ["--output", str(history / "n.md")]

    assert release.main(["--root", str(history), *arguments]) == 2

    assert "v9.0.0" in capsys.readouterr().err


# --- the setup file --------------------------------------------------------------------------------


def test_the_setup_file_runs_the_released_image_and_builds_nothing(tmp_path: Path):
    arguments = ["setup", "v0.1.0", "--digest", DIGEST, "--output", str(tmp_path / "out")]
    assert release.main(["--root", str(CHECKOUT), *arguments]) == 0

    folder = "feather-connect-0.1.0-setup"
    with zipfile.ZipFile(tmp_path / "out" / f"{folder}.zip") as archive:
        assert sorted(archive.namelist()) == sorted(f"{folder}/{name}" for name in release.SETUP_FILES)
        texts = {name: archive.read(f"{folder}/{name}").decode() for name in release.SETUP_FILES}
    images = re.findall(r"^    image: (.+)$", texts["compose.yaml"], re.MULTILINE)
    assert images == [f"ghcr.io/feather-tools/fcon@{DIGEST}"] * 3 + ["caddy:2"]
    assert "build:" not in texts["compose.yaml"]
    assert "docker compose up -d\n" in texts["compose.yaml"]
    assert not [name for name, text in texts.items() if "deploy/" in text or "--build" in text or "checkout" in text]


def test_a_compose_file_of_another_shape_is_refused(tmp_path: Path):
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    for name in release.SETUP_FILES:
        (deploy / name).write_text("name: fcon\n", encoding="utf-8")

    with pytest.raises(release.ReleaseError, match="in 0 services, not 3"):
        release.setup_texts(deploy, "fcon@sha256:1")


def test_a_text_that_is_no_digest_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit):
        release.main(["setup", "v0.1.0", "--digest", "latest", "--output", str(tmp_path)])

    assert "'latest' is not a digest" in capsys.readouterr().err


# --- the wheels and the index ------------------------------------------------------------------------


def test_only_the_released_packages_are_built(tmp_path: Path):
    runner = Runner()

    assert release.main(["--root", str(tmp_path), "build", "--output", str(tmp_path / "out")], run=runner) == 0

    assert [command[3] for command in runner.commands] == list(release.RELEASED)


def test_a_build_that_fails_is_a_problem_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    code = release.main(["--root", str(tmp_path), "build", "--output", str(tmp_path / "out")], run=Runner(fails=True))

    assert code == 2
    assert "--package fcon-sdk" in capsys.readouterr().err


@pytest.fixture
def wheels(tmp_path: Path) -> Path:
    """A folder of three wheels: fcon-sdk 0.1.0 and 0.2.0, and fcon-connector-http 0.2.0."""
    folder = tmp_path / "wheels"
    folder.mkdir()
    for name in ("fcon_sdk-0.1.0", "fcon_sdk-0.2.0", "fcon_connector_http-0.2.0"):
        (folder / f"{name}-py3-none-any.whl").write_bytes(name.encode())
    return folder


def test_the_index_lists_every_version_with_its_sha256(tmp_path: Path, wheels: Path):
    assert release.main(["index", "--wheels", str(wheels), "--output", str(tmp_path / "site")]) == 0

    simple = tmp_path / "site" / "simple"
    page = (simple / "fcon-sdk" / "index.html").read_text(encoding="utf-8")
    for version in ("0.1.0", "0.2.0"):
        name = f"fcon_sdk-{version}-py3-none-any.whl"
        assert f'<a href="{name}#sha256={hashlib.sha256((wheels / name).read_bytes()).hexdigest()}">{name}</a>' in page
        assert (simple / "fcon-sdk" / name).read_bytes() == (wheels / name).read_bytes()
    listed = re.findall(r'<a href="([^"]+)">', (simple / "index.html").read_text(encoding="utf-8"))
    assert listed == ["fcon-connector-http/", "fcon-sdk/"]


def test_an_index_of_nothing_is_never_written(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (tmp_path / "none").mkdir()

    assert release.main(["index", "--wheels", str(tmp_path / "none"), "--output", str(tmp_path / "site")]) == 2

    assert "the index would be empty" in capsys.readouterr().err
    assert not (tmp_path / "site").exists()


class _Site(SimpleHTTPRequestHandler):
    """The published site: its files, but /moved/ leads elsewhere, as a release's own files do."""

    def do_GET(self) -> None:
        """A redirect under /moved/, else the file."""
        if self.path.startswith("/moved/"):
            self.send_response(302)
            self.send_header("Location", self.path.replace("/moved/", "/simple/"))
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:
        """Nothing: the tests' output stays quiet."""


@pytest.fixture
def published(tmp_path: Path, wheels: Path) -> Iterator[str]:
    """The index of the wheels, published on 127.0.0.1: the site's address."""
    release.write_index(wheels, tmp_path / "site")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Site, directory=tmp_path / "site"))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    thread.join()
    server.server_close()


def test_a_published_index_with_every_wheel_passes(wheels: Path, published: str, capsys: pytest.CaptureFixture[str]):
    assert release.main(["check-index", "--wheels", str(wheels), "--index", f"{published}/simple/"]) == 0

    assert "gives the 3 wheels" in capsys.readouterr().out


def test_an_index_that_redirects_is_refused_as_a_server_refuses_it(wheels: Path, published: str):
    with pytest.raises(release.ReleaseError, match="could not be fetched: it answered 302"):
        release.check_index(wheels, f"{published}/moved/")


def test_an_index_out_of_reach_is_said_so(wheels: Path):
    with pytest.raises(release.ReleaseError, match="could not be fetched"):
        release.check_index(wheels, "http://127.0.0.1:9/simple/")


def test_a_wheel_the_index_does_not_list_is_named(wheels: Path, published: str):
    (wheels / "fcon_sdk-0.3.0-py3-none-any.whl").write_bytes(b"new")

    with pytest.raises(release.ReleaseError, match=r"does not list fcon_sdk-0\.3\.0"):
        release.check_index(wheels, f"{published}/simple/")


def test_a_wheel_with_other_contents_is_named(tmp_path: Path, wheels: Path, published: str):
    name = "fcon_sdk-0.2.0-py3-none-any.whl"
    (tmp_path / "site" / "simple" / "fcon-sdk" / name).write_bytes(b"something else")

    with pytest.raises(release.ReleaseError, match=rf"another file than this release's {name}"):
        release.check_index(wheels, f"{published}/simple/")
