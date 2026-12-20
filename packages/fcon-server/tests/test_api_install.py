"""Installing, withdrawing and uninstalling through the API (package-install, design decision 5).

`POST /api/v1/packages/{package}/install` (a `version` or none, `trial`), and
`POST /api/v1/packages/{package}/{version}/withdraw | uninstall` (a `reason`, which a protected
environment needs), for an operator or above. A refused command is answered in the API's form:
404 for a version not published here, 409 for one withdrawn, being installed, not installed or
in use. The status of each refusal is pure; the requests are marked.
"""

import secrets
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from registry_kit import a_package_file

from fcon_server.api.errors import as_api_error
from fcon_server.app import create_app
from fcon_server.registry.install_refusals import Reason, VersionActionRefusedError
from fcon_server.signing import SecretKeys
from fcon_server.users.rights import Role

type MakeToken = Callable[..., str]
KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")


@pytest.mark.parametrize(
    ("reason", "status"),
    [("not-found", 404), ("withdrawn", 409), ("installing", 409), ("not-installed", 409), ("in-use", 409)],
)
def test_a_refused_command_is_answered_with_the_status_of_its_reason(reason: Reason, status: int):
    refusal = as_api_error(VersionActionRefusedError("uninstall", reason, "what is wrong", "What to do."))

    assert refusal is not None
    assert (refusal.status, refusal.code, refusal.message, refusal.fix) == (
        status,
        f"uninstall-{reason}",
        "what is wrong",
        "What to do.",
    )


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def published(api: TestClient, make_token: MakeToken, tmp_path: Path) -> str:
    """A package of a name of its own, its version 1.3 published through the API; its name."""
    package = f"shop-{secrets.token_hex(3)}"
    file = a_package_file(tmp_path, package=package)
    answer = api.put(
        f"/api/v1/packages/{package}/1.3",
        content=file.path.read_bytes(),
        headers=as_(make_token(Role.OPERATOR, may_only_publish=True)) | {"X-Fcon-Checksum": file.checksum},
    )
    assert answer.status_code == 200, answer.text
    return package


@pytest.mark.database
def test_an_operator_installs_a_published_version(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(
        f"/api/v1/packages/{package}/install", json={"version": "1.3"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert answer.status_code == 200
    assert {key: answer.json()[key] for key in ("package", "version", "state", "chosen", "refusal")} == {
        "package": package,
        "version": "1.3",
        "state": "installing",
        "chosen": False,
        "refusal": None,
    }


@pytest.mark.database
def test_without_a_version_the_chosen_one_is_said(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(f"/api/v1/packages/{package}/install", json={}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.json()["version"], answer.json()["chosen"]) == ("1.3", True)


@pytest.mark.database
def test_a_viewer_cannot_install(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(f"/api/v1/packages/{package}/install", json={}, headers=as_(make_token(Role.VIEWER)))

    assert (answer.status_code, answer.json()["error"]["message"]) == (
        403,
        "only an operator or above may install package versions",
    )


@pytest.mark.database
def test_a_publishing_token_cannot_install(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)
    token = make_token(Role.OPERATOR, may_only_publish=True)

    answer = api.post(f"/api/v1/packages/{package}/install", json={}, headers=as_(token))

    assert (answer.status_code, answer.json()["error"]["message"]) == (403, "the token may only publish")


@pytest.mark.database
@pytest.mark.parametrize("body", [{"version": 13}, {"version": "1.3\n"}, {"trial": "yes"}], ids=repr)
def test_an_install_of_another_form_is_refused(api: TestClient, make_token: MakeToken, body: dict[str, object]):
    answer = api.post("/api/v1/packages/shop-flows/install", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


@pytest.mark.database
@pytest.mark.parametrize("path", ["shop%00flows/install", "shop-flows/1.3%0A/withdraw", "shop-flows/1.3%0A/uninstall"])
def test_an_address_with_a_control_character_is_refused(api: TestClient, make_token: MakeToken, path: str):
    answer = api.post(f"/api/v1/packages/{path}", json={"reason": "x"}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


@pytest.mark.database
def test_an_empty_version_asks_for_the_newest(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(
        f"/api/v1/packages/{package}/install", json={"version": ""}, headers=as_(make_token(Role.OPERATOR))
    )

    assert answer.json()["chosen"] is True


@pytest.mark.database
def test_a_version_not_published_here_is_answered_404(api: TestClient, make_token: MakeToken):
    answer = api.post(
        "/api/v1/packages/shop-none/install", json={"version": "1.3"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "install-not-found")


@pytest.mark.database
def test_an_operator_withdraws_a_version(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(
        f"/api/v1/packages/{package}/1.3/withdraw",
        json={"reason": "a bad release"},
        headers=as_(make_token(Role.OPERATOR)),
    )

    assert (answer.status_code, answer.json()["file_removed"], answer.json()["already"]) == (200, True, False)


@pytest.mark.database
def test_a_version_not_installed_is_answered_409_to_an_uninstall(
    api: TestClient, make_token: MakeToken, tmp_path: Path
):
    package = published(api, make_token, tmp_path)

    answer = api.post(f"/api/v1/packages/{package}/1.3/uninstall", json={}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "uninstall-not-installed")


@pytest.fixture
def production(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app as the protected environment "production"."""
    app = create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    with TestClient(app) as client:
        yield client


@pytest.mark.database
@pytest.mark.parametrize("command", ["withdraw", "uninstall"])
def test_a_protected_environment_needs_a_reason(
    production: TestClient, make_token: MakeToken, tmp_path: Path, command: str
):
    package = published(production, make_token, tmp_path)

    answer = production.post(
        f"/api/v1/packages/{package}/1.3/{command}", json={}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["message"]) == (
        422,
        "production needs a reason for every change",
    )


@pytest.mark.database
def test_a_protected_environment_installs_with_no_reason(production: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(production, make_token, tmp_path)

    answer = production.post(f"/api/v1/packages/{package}/install", json={}, headers=as_(make_token(Role.OPERATOR)))

    assert answer.status_code == 200
