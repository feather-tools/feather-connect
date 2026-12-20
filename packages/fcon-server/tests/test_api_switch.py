"""Switching through the API, and retrying on the switched-on version (package-switch, design decisions 6 and 7).

`POST /api/v1/packages/{package}/switch` takes a `version`, or `cancel` or `restart`, and a
`reason`, which a protected environment needs; an operator or above. `GET /api/v1/packages`
lists each package, for a viewer. `POST /api/v1/tasks/{id}/retry` takes
`on_switched_on_version`. A refusal is answered in the API's form; its status is pure, the
requests are marked.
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
from fcon_server.registry.retries import NotInstalledError
from fcon_server.signing import SecretKeys
from fcon_server.users.rights import Role

type MakeToken = Callable[..., str]
KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")


@pytest.mark.parametrize(("reason", "status"), [("not-found", 404), ("not-ready", 409), ("no-switch", 409)])
def test_a_refused_switch_is_answered_with_the_status_of_its_reason(reason: Reason, status: int):
    refusal = as_api_error(VersionActionRefusedError("switch", reason, "what is wrong", "What to do."))

    assert refusal is not None
    assert (refusal.status, refusal.code) == (status, f"switch-{reason}")


def test_a_retry_of_a_version_no_longer_installed_is_answered_409():
    refusal = as_api_error(NotInstalledError("shop-flows 1.2 is no longer installed", "Run it elsewhere."))

    assert refusal is not None
    assert (refusal.status, refusal.code, refusal.message, refusal.fix) == (
        409,
        "retry-not-installed",
        "shop-flows 1.2 is no longer installed",
        "Run it elsewhere.",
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
        headers=as_(make_token(Role.OPERATOR)) | {"X-Fcon-Checksum": file.checksum},
    )
    assert answer.status_code == 200, answer.text
    return package


@pytest.mark.database
def test_a_viewer_lists_the_packages(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.get("/api/v1/packages", headers=as_(make_token(Role.VIEWER)))

    assert answer.status_code == 200
    listed = {each["package"]: each for each in answer.json()["packages"]}
    assert {key: listed[package][key] for key in ("live", "checksum", "target", "state", "live_withdrawn")} == {
        "live": None,
        "checksum": None,
        "target": None,
        "state": "none",
        "live_withdrawn": False,
    }


@pytest.mark.database
def test_a_viewer_cannot_switch(api: TestClient, make_token: MakeToken):
    answer = api.post(
        "/api/v1/packages/shop-flows/switch", json={"version": "1.3"}, headers=as_(make_token(Role.VIEWER))
    )

    assert answer.status_code == 403


@pytest.mark.database
def test_a_switch_to_a_version_not_installed_is_answered_409(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(
        f"/api/v1/packages/{package}/switch", json={"version": "1.3"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["code"], answer.json()["error"]["message"]) == (
        409,
        "switch-not-ready",
        f"{package} 1.3 is not installed",
    )


@pytest.mark.database
def test_a_switch_to_a_version_not_published_is_answered_404(api: TestClient, make_token: MakeToken):
    answer = api.post(
        "/api/v1/packages/shop-none/switch", json={"version": "1.3"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "switch-not-found")


@pytest.mark.database
def test_cancelling_with_no_switch_in_progress_is_answered_409(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = published(api, make_token, tmp_path)

    answer = api.post(
        f"/api/v1/packages/{package}/switch", json={"cancel": True}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "switch-no-switch")


@pytest.mark.database
def test_restarting_a_switch_that_has_not_failed_is_answered_409(
    api: TestClient, make_token: MakeToken, tmp_path: Path
):
    package = published(api, make_token, tmp_path)

    answer = api.post(
        f"/api/v1/packages/{package}/switch", json={"restart": True}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "switch-not-failed")


@pytest.mark.database
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"version": 13},
        {"version": "1.3\n"},
        {"version": "1.3", "cancel": True},
        {"cancel": "yes"},
        {"cancel": True, "restart": True},
    ],
    ids=repr,
)
def test_a_switch_of_another_form_is_refused(api: TestClient, make_token: MakeToken, body: dict[str, object]):
    answer = api.post("/api/v1/packages/shop-flows/switch", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


@pytest.fixture
def production(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app as the protected environment "production"."""
    app = create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    with TestClient(app) as client:
        yield client


@pytest.mark.database
@pytest.mark.parametrize("body", [{"version": "1.3"}, {"cancel": True}, {"restart": True}], ids=repr)
def test_a_protected_environment_needs_a_reason_to_switch(
    production: TestClient, make_token: MakeToken, body: dict[str, object]
):
    answer = production.post("/api/v1/packages/shop-flows/switch", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["message"]) == (
        422,
        "production needs a reason for every change",
    )


@pytest.mark.database
def test_a_retry_takes_on_switched_on_version_as_true_or_false(api: TestClient, make_token: MakeToken):
    answer = api.post(
        "/api/v1/tasks/00000000-0000-0000-0000-000000000000/retry",
        json={"row_version": 1, "on_switched_on_version": "yes"},
        headers=as_(make_token(Role.OPERATOR)),
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")
