"""Tests of `fcon install`, `fcon withdraw`, `fcon uninstall` and `fcon publish --install` (package-install, decision 5).

Each posts to the environment's API and says what came back: the version installed (with its
checksum and publisher, and that it was chosen when none was named), already installed, waiting
for a worker, still installing, or refused with the server's problem and fix (exit code 2). The
API's call is a stand-in here, recording what was asked; the server's own tests install for real.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from registry_kit import a_package_file

from fcon_cli import installing, publishing
from fcon_cli.environments import Environment
from fcon_cli.project.findings import UsedWronglyError

TOKEN = "fcon_" + "t" * 43
CHECKSUM = "c" * 64
type Fcon = Callable[..., tuple[int, str]]


class Api:
    """The API's answers, in order, and every call asked: its method, path, body and wait."""

    def __init__(self, *answers: dict[str, Any] | UsedWronglyError) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str, dict[str, object] | None, float]] = []

    def call(
        self, env: Environment, method: str, path: str, body: dict[str, object] | None = None, *, timeout_s: float = 60
    ) -> dict[str, object]:
        self.asked.append((method, path, body, timeout_s))
        answer = self.answers.pop(0)
        if isinstance(answer, UsedWronglyError):
            raise answer
        return answer


@pytest.fixture
def staging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_ENV_STAGING_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", TOKEN)


def answering(monkeypatch: pytest.MonkeyPatch, *answers: dict[str, Any] | UsedWronglyError) -> Api:
    api = Api(*answers)
    monkeypatch.setattr(installing, "call", api.call)
    return api


def shown(state: str = "installed", **changes: object) -> dict[str, Any]:
    """The API's answer to an install of shop-flows 1.3."""
    answer: dict[str, Any] = {
        "package": "shop-flows",
        "version": "1.3",
        "checksum": CHECKSUM,
        "published_by": "token:4",
        "state": state,
        "chosen": False,
        "already": False,
        "waiting_for_worker": False,
        "refusal": None,
    }
    return answer | changes


def removed(**changes: object) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "package": "shop-flows",
        "version": "1.3",
        "checksum": CHECKSUM,
        "file_removed": False,
        "already": False,
        "libraries_removed": 0,
    }
    return answer | changes


@pytest.mark.usefixtures("staging")
def test_install_posts_the_version_named_and_waits_for_the_outcome(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    api = answering(monkeypatch, shown())

    code, output = fcon("install", "shop-flows", "1.3", "--env", "staging")

    assert api.asked == [("POST", "/api/v1/packages/shop-flows/install", {"version": "1.3", "trial": False}, 120)]
    assert (code, output.splitlines()) == (0, [f"installed shop-flows 1.3, checksum {CHECKSUM}, published by token:4"])


@pytest.mark.usefixtures("staging")
def test_install_without_a_version_says_which_it_chose(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    api = answering(monkeypatch, shown(chosen=True))

    _, output = fcon("install", "shop-flows", "--trial", "--env", "staging")

    assert api.asked[0][2] == {"version": None, "trial": True}
    assert output.splitlines() == [
        f"chose shop-flows 1.3, the newest not withdrawn, checksum {CHECKSUM}, published by token:4",
        "installed shop-flows 1.3",
    ]


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (shown(already=True), f"shop-flows 1.3 is already installed, checksum {CHECKSUM}"),
        (shown("installing", waiting_for_worker=True), "installing shop-flows 1.3: waiting for a worker"),
        (
            shown("installing"),
            "shop-flows 1.3 is still installing: run fcon install shop-flows 1.3 --env staging again to see its state",
        ),
    ],
    ids=["already", "waiting", "still"],
)
def test_install_says_where_the_version_stands(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], said: str
):
    answering(monkeypatch, answer)

    code, output = fcon("install", "shop-flows", "1.3", "--env", "staging")

    assert (code, output.splitlines()[-1]) == (0, said)


@pytest.mark.usefixtures("staging")
def test_a_refused_install_says_its_check_problem_and_fix(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    refusal = {"check": "load", "problem": "the package's code failed when it was imported", "fix": "Fix it."}
    answering(monkeypatch, shown("refused", refusal=refusal))

    code, output = fcon("install", "shop-flows", "1.3", "--env", "staging")

    assert code == 2
    assert output.splitlines()[0] == (
        "error: shop-flows 1.3: the package's code failed when it was imported [install-load]."
    )
    assert "Fix it." in output


@pytest.mark.usefixtures("staging")
def test_withdraw_posts_the_reason_and_says_the_file_went(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    api = answering(monkeypatch, removed(file_removed=True, libraries_removed=1))

    code, output = fcon("withdraw", "shop-flows", "1.3", "--reason", "a bad release", "--env", "staging")

    assert api.asked == [("POST", "/api/v1/packages/shop-flows/1.3/withdraw", {"reason": "a bad release"}, 60)]
    assert (code, output.splitlines()) == (
        0,
        ["withdrew shop-flows 1.3: its file is removed, and 1 library wheel no kept version uses"],
    )


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (removed(), "withdrew shop-flows 1.3: it stays installed, and no install chooses it"),
        (removed(already=True), "shop-flows 1.3 is already withdrawn"),
    ],
    ids=["installed", "already"],
)
def test_withdraw_says_what_it_did(fcon: Fcon, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], said: str):
    answering(monkeypatch, answer)

    assert fcon("withdraw", "shop-flows", "1.3", "--env", "staging")[1].splitlines() == [said]


@pytest.mark.usefixtures("staging")
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (removed(), "uninstalled shop-flows 1.3: its catalog, runs and data stay, and it can be installed again"),
        (removed(file_removed=True), "uninstalled shop-flows 1.3: it is withdrawn, so its file is removed"),
    ],
    ids=["kept", "withdrawn"],
)
def test_uninstall_says_what_it_did(fcon: Fcon, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], said: str):
    api = answering(monkeypatch, answer)

    assert fcon("uninstall", "shop-flows", "1.3", "--env", "staging")[1].splitlines() == [said]
    assert api.asked[0][:3] == ("POST", "/api/v1/packages/shop-flows/1.3/uninstall", {"reason": None})


@pytest.mark.usefixtures("staging")
def test_an_unexpected_install_answer_is_said_so(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    answering(monkeypatch, {"package": "shop-flows"})

    code, output = fcon("install", "shop-flows", "1.3", "--env", "staging")

    assert (code, "unexpected-answer" in output) == (2, True)


# fcon publish --install


def published(checksum: str) -> dict[str, Any]:
    return {"package": "shop-flows", "version": "1.3", "checksum": checksum, "already": False, "libraries": []}


def publishing_answers(monkeypatch: pytest.MonkeyPatch, checksum: str) -> None:
    """The publish's call answering that shop-flows 1.3 was published with `checksum`."""

    def put_file(*_args: object, **_kwargs: object) -> dict[str, Any]:
        return published(checksum)

    monkeypatch.setattr(publishing, "put_file", put_file)


@pytest.mark.usefixtures("staging")
def test_publish_then_install_says_both(fcon: Fcon, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    file = a_package_file(tmp_path / "dist")
    publishing_answers(monkeypatch, file.checksum)
    api = answering(monkeypatch, shown(checksum=file.checksum))

    code, output = fcon("publish", str(file.path), "--install", "--env", "staging")

    assert api.asked[0][:3] == ("POST", "/api/v1/packages/shop-flows/install", {"version": "1.3", "trial": False})
    assert (code, output.splitlines()) == (
        0,
        [
            f"published shop-flows 1.3, checksum {file.checksum}",
            f"installed shop-flows 1.3, checksum {file.checksum}, published by token:4",
        ],
    )


@pytest.mark.usefixtures("staging")
def test_a_token_that_may_only_publish_is_told_who_installs(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    file = a_package_file(tmp_path / "dist")
    publishing_answers(monkeypatch, file.checksum)
    refused = UsedWronglyError("not-allowed", "environment staging", "the token may only publish", "Use another.")
    answering(monkeypatch, refused)

    code, output = fcon("publish", str(file.path), "--install", "--env", "staging")

    assert (code, output.splitlines()[-1]) == (
        0,
        (
            "installing shop-flows 1.3 needs an operator: the token may only publish;"
            " an operator runs fcon install shop-flows 1.3 --env staging"
        ),
    )


@pytest.mark.usefixtures("staging")
def test_another_refusal_of_the_install_after_a_publish_is_said(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    file = a_package_file(tmp_path / "dist")
    publishing_answers(monkeypatch, file.checksum)
    answering(monkeypatch, UsedWronglyError("cannot-reach", "environment staging", "cannot reach staging", "Check."))

    code, output = fcon("publish", str(file.path), "--install", "--env", "staging")

    assert (code, "cannot reach staging" in output) == (2, True)
