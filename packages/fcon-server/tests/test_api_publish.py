"""Publishing a package version through the API (package-registry, design decisions 3 and 7).

`PUT /api/v1/packages/{package}/{version}` takes the package file as its body, streamed, with its
length and its checksum (`X-Fcon-Checksum`) in headers, and answers what was kept, or the API's
refusal: 403 for the rights, 409 another checksum, 413 over the cap or the quota, 429 the rate,
422 any other check, 502 an index out of reach. A token that may only publish is refused every
other route. The status of each refusal is pure; the requests are marked.
"""

import asyncio
import json
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import httpx2
import pytest
from fastapi.testclient import TestClient
from registry_kit import Library, PackageFile, a_package_file

from fcon_server.api.errors import as_api_error
from fcon_server.app import create_app
from fcon_server.registry.refusals import Check, PublishRefusedError
from fcon_server.signing import SecretKeys
from fcon_server.users.rights import Role

type MakeToken = Callable[..., str]
KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")


@pytest.mark.parametrize(
    ("check", "status"),
    [
        ("size", 413),
        ("quota", 413),
        ("rate", 429),
        ("version", 409),
        ("index", 502),
        ("checksum", 422),
        ("description", 422),
        ("contract", 422),
        ("lock", 422),
        ("file", 422),
    ],
)
def test_a_refused_publish_is_answered_with_the_status_of_its_check(check: Check, status: int):
    refusal = as_api_error(PublishRefusedError(check, "what is wrong", "What to do."))

    assert refusal is not None
    assert (refusal.status, refusal.code, refusal.message, refusal.fix) == (
        status,
        f"publish-{check}",
        "what is wrong",
        "What to do.",
    )


def a_package() -> str:
    return f"shop-{secrets.token_hex(3)}"


def a_library() -> Library:
    """A library no other test publishes: the database is the session's, and a library already in it is kept, not bundled."""
    return Library(f"tidy-{secrets.token_hex(3)}", "2.1", secrets.token_bytes(20))


def put(api: TestClient, token: str, file: PackageFile, package: str, version: str = "1.3") -> httpx2.Response:
    return api.put(
        f"/api/v1/packages/{package}/{version}",
        content=file.path.read_bytes(),
        headers={"Authorization": f"Bearer {token}", "X-Fcon-Checksum": file.checksum},
    )


@pytest.mark.database
def test_a_publishing_token_publishes_a_version(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package, library = a_package(), a_library()
    file = a_package_file(tmp_path, package=package, libraries=[library], bundled=True)

    answer = put(api, make_token(Role.OPERATOR, may_only_publish=True), file, package)

    assert (answer.status_code, answer.json()) == (
        200,
        {
            "package": package,
            "version": "1.3",
            "checksum": file.checksum,
            "already": False,
            "libraries": [
                {"name": library.name, "version": "2.1", "filename": library.wheel.filename, "source": "bundled"}
            ],
        },
    )


@pytest.mark.database
def test_the_same_file_again_is_answered_already_published(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()
    file = a_package_file(tmp_path, package=package)
    token = make_token(Role.OPERATOR, may_only_publish=True)
    put(api, token, file, package)

    answer = put(api, token, file, package)

    assert (answer.status_code, answer.json()["already"]) == (200, True)


@pytest.mark.database
def test_a_viewers_token_cannot_publish(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()

    answer = put(api, make_token(Role.VIEWER), a_package_file(tmp_path, package=package), package)

    assert (answer.status_code, answer.json()["error"]["message"]) == (
        403,
        "only an operator or above may publish package versions",
    )


@pytest.mark.database
def test_a_publishing_token_is_refused_everything_else(api: TestClient, make_token: MakeToken):
    token = make_token(Role.OPERATOR, may_only_publish=True)

    answer = api.get("/api/v1/runs", headers={"Authorization": f"Bearer {token}"})

    assert (answer.status_code, answer.json()["error"]["message"]) == (403, "the token may only publish")


@pytest.mark.database
def test_another_file_under_the_same_number_is_refused_with_409(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()
    token = make_token(Role.OPERATOR, may_only_publish=True)
    put(api, token, a_package_file(tmp_path / "first", package=package), package)

    answer = put(api, token, a_package_file(tmp_path / "again", package=package, flow_code=b"changed"), package)

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "publish-version")


@pytest.mark.database
def test_a_refused_check_is_answered_with_its_problem_and_fix(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()
    file = a_package_file(tmp_path, package=package, contract=99)

    answer = put(api, make_token(Role.OPERATOR, may_only_publish=True), file, package)

    error = answer.json()["error"]
    assert (answer.status_code, error["code"], error["fix"]) == (
        422,
        "publish-contract",
        "Upgrade the server, or build with an older flow library.",
    )
    assert 'not supported by "staging"' in error["message"]


@pytest.mark.database
def test_a_body_without_its_length_is_refused(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()
    file = a_package_file(tmp_path, package=package)

    def chunked() -> Iterator[bytes]:
        yield file.path.read_bytes()

    answer = api.put(
        f"/api/v1/packages/{package}/1.3",
        content=chunked(),
        headers={
            "Authorization": f"Bearer {make_token(Role.OPERATOR, may_only_publish=True)}",
            "X-Fcon-Checksum": file.checksum,
        },
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (411, "length-required")


@pytest.mark.parametrize("checksum", [None, "A" * 64, "a" * 63], ids=["missing", "upper-case", "short"])
@pytest.mark.database
def test_a_checksum_that_is_not_64_hex_digits_is_refused(
    api: TestClient, make_token: MakeToken, tmp_path: Path, checksum: str | None
):
    package = a_package()
    headers = {"Authorization": f"Bearer {make_token(Role.OPERATOR, may_only_publish=True)}"}
    if checksum is not None:
        headers["X-Fcon-Checksum"] = checksum

    answer = api.put(f"/api/v1/packages/{package}/1.3", content=b"x", headers=headers)

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


@pytest.fixture
def production(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app as the protected environment "production"."""
    app = create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    with TestClient(app) as client:
        yield client


@pytest.mark.database
def test_ci_publishes_to_production_without_a_reason(production: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()
    file = a_package_file(tmp_path, package=package)

    answer = put(production, make_token(Role.OPERATOR, may_only_publish=True), file, package)

    assert (answer.status_code, answer.json()["already"]) == (200, False)


@pytest.mark.database
def test_an_upload_cut_off_is_answered_as_cut_off(api: TestClient, make_token: MakeToken, tmp_path: Path):
    package = a_package()
    file = a_package_file(tmp_path, package=package, flow_code=bytes(range(256)) * 100)
    headers = [
        (b"authorization", f"Bearer {make_token(Role.OPERATOR, may_only_publish=True)}".encode()),
        (b"x-fcon-checksum", file.checksum.encode()),
        (b"content-length", str(file.length).encode()),
        (b"host", b"testserver"),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "PUT",
        "scheme": "http",
        "path": f"/api/v1/packages/{package}/1.3",
        "raw_path": f"/api/v1/packages/{package}/1.3".encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    arriving: list[dict[str, object]] = [
        {"type": "http.request", "body": file.path.read_bytes()[:100], "more_body": True},
        {"type": "http.disconnect"},
    ]
    sent: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return arriving.pop(0) if arriving else {"type": "http.disconnect"}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    asyncio.run(api.app(scope, receive, send))  # pyright: ignore[reportArgumentType] - an ASGI call by hand

    started = next(message for message in sent if message["type"] == "http.response.start")
    body = b"".join(
        cast(bytes, message.get("body", b"")) for message in sent if message["type"] == "http.response.body"
    )
    assert (started["status"], json.loads(body)["error"]["code"]) == (400, "upload-cut-off")
