"""Tests of `fcon secrets reseal` (spec: secrets-key; reseal-secrets design decisions 1 and 5).

An administrator runs it on the server's machine with the server's settings, naming themselves
with `--by`. The first tests fake the service, so what the command says and its exit code
are checked without a database; the marked one runs on a database of its own.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from fcon_cli import stored_secrets
from fcon_cli.main import main
from fcon_cli.services import cli_caller
from fcon_server.connections.refusals import NoEncryptionKeyError
from fcon_server.connections.sealing import EncryptionKey, new_key_text
from fcon_server.registry.administration import NewIndex, add_index
from fcon_server.resealing import NotOpened, Resealed
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.managing import NoSuchUserError
from fcon_server.users.rights import Action, Caller, NotAllowedError, Role
from fcon_server.users.tenant import request_tenant
from fcon_server.users.tokens import UserDisabledError

CAN_GO = "Nothing needs the previous key any more: FCON_ENCRYPTION_KEY_PREVIOUS can be removed."
LOST = NotOpened(request_tenant(), "the secret api-key of erp", "is broken", "set it again")
TOKEN = NotOpened("another", "the access token of the read side of pos", "is broken", "nothing to do", False)


class FakeResealing:
    """The service, ending as told and keeping who called it with which key."""

    def __init__(self) -> None:
        self.ends: Resealed | BaseException = Resealed(0, (), 0)
        self.calls: list[tuple[str, str | None, bool]] = []

    def reseal(self, _store: object, caller: Caller, key: EncryptionKey | None) -> Resealed:
        self.calls.append((caller.context.actor, caller.context.reason, key is not None))
        if isinstance(self.ends, BaseException):
            raise self.ends
        return self.ends


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeResealing:
    """The service faked in the command's module; a database address that is never reached; no .env."""
    service = FakeResealing()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", "postgresql://fcon@127.0.0.1:1/never-reached")
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", new_key_text())
    monkeypatch.delenv("FCON_ENCRYPTION_KEY_PREVIOUS", raising=False)

    def open_store(_settings: object) -> object:
        return object()

    monkeypatch.setattr(stored_secrets, "open_store", open_store)
    monkeypatch.setattr(stored_secrets, "reseal", service.reseal)

    def named_caller(_store: object, context: Context, name: str) -> Caller:
        if name == "nobody":
            raise NoSuchUserError(name)
        if name == "gone":
            raise UserDisabledError(name)
        return Caller(replace(context, actor=f"user:{name}"), Role.ADMINISTRATOR)

    monkeypatch.setattr(stored_secrets, "named_caller", named_caller)
    return service


@pytest.mark.parametrize(
    ("ended", "code", "said"),
    [
        (Resealed(0, (), 0), 0, ["no secret was left to seal again.", CAN_GO]),
        (Resealed(1, (), 0), 0, ["sealed 1 secret again under FCON_ENCRYPTION_KEY.", CAN_GO]),
        (
            Resealed(2, (LOST,), 0),
            1,
            [
                "sealed 2 secrets again under FCON_ENCRYPTION_KEY.",
                "not sealed again: the secret api-key of erp is broken; set it again.",
                CAN_GO,
            ],
        ),
        (
            Resealed(0, (TOKEN,), 0),
            0,
            [
                "no secret was left to seal again.",
                "not sealed again: the access token of the read side of pos (tenant another) is broken; nothing to do.",
                CAN_GO,
            ],
        ),
        (
            Resealed(2, (), 1),
            1,
            [
                "sealed 2 secrets again under FCON_ENCRYPTION_KEY.",
                (
                    "Keep FCON_ENCRYPTION_KEY_PREVIOUS: 1 secret came under another key meanwhile, so a server or worker "
                    "still runs with it. Restart each with the new FCON_ENCRYPTION_KEY, then run fcon secrets reseal again."
                ),
            ],
        ),
    ],
    ids=["nothing left", "one", "one no key opens", "a token a worker replaces", "one sealed under the old key since"],
)
def test_the_command_says_how_the_run_ended_and_whether_the_previous_key_can_go(
    fake: FakeResealing, capsys: pytest.CaptureFixture[str], ended: Resealed, code: int, said: list[str]
):
    fake.ends = ended

    assert main(["secrets", "reseal", "--by", "ann"]) == code
    assert capsys.readouterr().out.splitlines() == said


def test_the_run_is_the_named_administrators_its_reason_naming_the_command(fake: FakeResealing):
    main(["secrets", "reseal", "--by", "ann", "--reason", "a colleague left"])

    assert fake.calls == [("user:ann", "fcon secrets reseal: a colleague left", True)]


def test_with_no_reason_given_the_reason_is_the_command(fake: FakeResealing):
    main(["secrets", "reseal", "--by", "ann"])

    assert [reason for _, reason, _ in fake.calls] == ["fcon secrets reseal"]


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        ([], "the following arguments are required: --by"),
        (["--by", "nobody"], "no user is named nobody"),
        (["--by", "gone"], "the user gone is disabled"),
    ],
    ids=["no name", "an unknown one", "a disabled one"],
)
def test_without_an_active_users_name_nothing_runs(
    fake: FakeResealing, capsys: pytest.CaptureFixture[str], arguments: list[str], said: str
):
    assert main(["secrets", "reseal", *arguments]) == 2
    assert said in capsys.readouterr().err
    assert fake.calls == []


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (NoEncryptionKeyError(), "give the server FCON_ENCRYPTION_KEY"),
        (KeyboardInterrupt(), "Run it again for the rest: fcon secrets reseal"),
        (NotAllowedError(Action.RESEAL_SECRETS), "ann may not: only an administrator or above may"),
        (StoreError(), "Run it again for the rest: fcon secrets reseal"),
    ],
    ids=["no key", "stopped with Ctrl+C", "not an administrator", "stopped by the database"],
)
def test_a_run_that_cannot_end_is_a_problem_said(
    fake: FakeResealing, capsys: pytest.CaptureFixture[str], raised: BaseException, said: str
):
    fake.ends = raised

    assert main(["secrets", "reseal", "--by", "ann"]) == 2
    assert said in capsys.readouterr().err


@pytest.mark.database
def test_a_password_sealed_under_the_previous_key_is_sealed_under_the_new_one(
    empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    upgrade(empty_database_url, SystemClock())
    old = new_key_text()
    store = Store(OneConnectionEach(empty_database_url, "fcon-test"), SystemClock(), new_id)
    index = NewIndex("https://packages.example.com/simple/", "team", "1nd3x-passw0rd")
    add_user(store, cli_caller(), NewUser("ann", "blue-harbour-lamp", Role.ADMINISTRATOR))
    add_index(store, cli_caller(), index, EncryptionKey(old))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", new_key_text())
    monkeypatch.setenv("FCON_ENCRYPTION_KEY_PREVIOUS", old)

    codes = [main(["secrets", "reseal", "--by", "ann"]), main(["secrets", "reseal", "--by", "ann"])]

    assert codes == [0, 0]
    assert capsys.readouterr().out.splitlines() == [
        "sealed 1 secret again under FCON_ENCRYPTION_KEY.",
        CAN_GO,
        "no secret was left to seal again.",
        CAN_GO,
    ]
