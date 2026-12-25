"""Publishing a package file on the Packages page, through the whole app (publish-page-and-roles, design decisions 1 to 4).

The form, for an operator or above; a file published, published already or refused with the words
and the status of the API; the install asked for with it. What a browser may send wrong: no token,
no file, no whole form, more than the cap, nothing for too long; none of it keeps a file on the
server. The form is sent by the test client as a browser sends it, or by hand, message by message.
"""

import secrets
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from pages_kit import Site, a_site, alert_of, form_of, page, row, signed_in, soup, words
from registry_kit import PackageFile, a_package_file
from switch_kit import operator
from upload_kit import FORM_TYPE, AFile, Answered, Arriving, answer_to, form_parts

from fcon_server import package_pages, uploads
from fcon_server.gate import LARGEST_FORM, THROWN_AWAY
from fcon_server.registry.administration import LimitsChange, set_limits
from fcon_server.registry.removing import withdraw
from fcon_server.store.errors import AlreadyExistsError, ChangedBySomeoneElseError
from fcon_server.users.rights import Role
from fcon_server.worker.heartbeats import start_worker

pytestmark = pytest.mark.database

PACKAGES = "/packages"
PACKAGE = "/packages/shop-flows"
CHOOSE = "Choose the package file: fcon build --bundle writes it in dist/."
NOT_WHOLE = "The form did not arrive whole: publish the file again."


@pytest.fixture
def site(empty_database_url: str) -> Site:
    """A database with nothing published."""
    return a_site(empty_database_url)


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


@pytest.fixture
def file(tmp_path: Path) -> PackageFile:
    """shop-flows 1.3, built."""
    return a_package_file(tmp_path)


def token_of(client: TestClient) -> str:
    """The session's form token, as every page has it."""
    token = page(client, "/").select_one("input[name=csrf_token]")
    assert token is not None
    return str(token["value"])


def send(client: TestClient, data: bytes, *, installs: bool = False, name: str = "shop-flows-1.3.fcon") -> Response:
    """Publishes the file `data`, as a browser sends the form."""
    fields = [
        ("csrf_token", token_of(client)),
        *([("install", "yes")] if installs else []),
        ("file", AFile(name, data)),
    ]
    return client.post(PACKAGES, content=form_parts(fields), headers={"content-type": FORM_TYPE})


def by_hand(client: TestClient, *rest: bytes, cut_off: bool = False, silent: bool = False) -> tuple[Answered, Arriving]:
    """The answer to a form whose token and tick arrive first, then `rest`; and how much of it was taken."""
    start = form_parts([("csrf_token", token_of(client)), ("install", "yes")], ends=False)
    arriving = Arriving([start, *rest], cut_off, silent)
    return answer_to(client, PACKAGES, arriving), arriving


def the_file(*chunks: bytes) -> list[bytes]:
    """The chunks of a file in a form: its first lines with the first chunk, the form's last line with the last."""
    whole = form_parts([("file", AFile("a.fcon", b"|"))])
    before, after = whole.split(b"|")
    return [before + chunks[0], *chunks[1:], after]


def kept(site: Site) -> list[tuple[Any, ...]]:
    """Every version and file the registry keeps."""
    with psycopg.connect(site.url) as connection:
        return connection.execute(
            "SELECT version FROM fcon.published_version UNION ALL SELECT sha256 FROM fcon.stored_file"
        ).fetchall()


def limit(site: Site, change: LimitsChange) -> None:
    """Sets the registry's limits."""
    set_limits(site.store, site.as_role(Role.ADMINISTRATOR), change)


@pytest.fixture
def temporary_files(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every temporary file the server makes for an upload."""
    made: list[Any] = []

    class Noted(tempfile.SpooledTemporaryFile[bytes]):
        """A temporary file, noted."""

        def __init__(self, max_size: int = 0) -> None:
            super().__init__(max_size)
            made.append(self)

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", Noted)
    return made


# -- the form ----------------------------------------------------------------------------------


def test_the_packages_offer_to_publish_one(client: TestClient):
    [button] = page(client, PACKAGES).select(".opens a.button")

    form = form_of(page(client, str(button["href"])), "Publish")

    assert (button.get_text(), form["enctype"], form["action"]) == (
        "Publish a package",
        "multipart/form-data",
        PACKAGES,
    )
    assert [(each["name"], each["type"]) for each in form.select("input")] == [
        ("csrf_token", "hidden"),
        ("file", "file"),
        ("install", "checkbox"),
    ]
    assert not form.select("input[checked]")


def test_the_form_says_the_most_a_file_may_have(site: Site, client: TestClient):
    limit(site, LimitsChange(file_bytes=20_000_000))

    [hint] = words(page(client, f"{PACKAGES}?add=yes"), "#publish-file-hint")

    assert hint == "The .fcon file that fcon build --bundle wrote in dist/, at most 20 MB."


# -- a file published --------------------------------------------------------------------------


def test_a_file_is_published_and_its_package_says_so(site: Site, client: TestClient, file: PackageFile):
    answer = send(client, file.path.read_bytes(), name="../../till-flows-9.9.fcon")

    assert (answer.status_code, answer.headers["location"]) == (303, f"{PACKAGE}?published=1.3")
    shown = page(client, answer.headers["location"])
    assert words(shown, ".notice") == ["shop-flows 1.3 is published."]
    assert row(shown, "1.3")[3:] == ["olive", "Install 1.3"]
    assert ("1.3",) in kept(site) and (file.checksum,) in kept(site)


def test_the_same_file_again_was_published_already(client: TestClient, file: PackageFile):
    send(client, file.path.read_bytes())

    answer = send(client, file.path.read_bytes())

    assert answer.headers["location"] == f"{PACKAGE}?already=1.3"
    assert words(page(client, answer.headers["location"]), ".notice") == [
        "shop-flows 1.3 was published already: nothing was published twice."
    ]


@pytest.mark.parametrize("field", ["published", "already"])
def test_an_address_can_t_say_a_version_is_published(client: TestClient, file: PackageFile, field: str):
    send(client, file.path.read_bytes())

    assert words(page(client, f"{PACKAGE}?{field}=9.9"), ".notice") == []


def test_a_large_file_waits_on_disk_until_it_is_published(
    site: Site, client: TestClient, tmp_path: Path, temporary_files: list[Any]
):
    large = a_package_file(tmp_path, flow_code=secrets.token_bytes(3_000_000))

    assert send(client, large.path.read_bytes()).status_code == 303

    [temporary] = temporary_files
    assert (temporary._rolled, temporary.closed) == (True, True)
    assert (large.checksum,) in kept(site)


# -- installed with it -------------------------------------------------------------------------


@pytest.fixture
def no_wait(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The installs waited for once their answers are sent; none is waited for here."""
    waited: list[str] = []

    def noted(_store: object, _caller: object, shown: Any) -> None:
        waited.append(shown.version)

    monkeypatch.setattr("fcon_server.package_pages.wait_for_install", noted)
    return waited


def test_a_file_is_installed_as_soon_as_it_is_published(
    site: Site, client: TestClient, file: PackageFile, no_wait: list[str]
):
    start_worker(site.store, site.context, "1.0", ())

    answer = send(client, file.path.read_bytes(), installs=True)

    shown = page(client, answer.headers["location"])
    assert words(shown, ".notice") == [
        "shop-flows 1.3 is published. Installing shop-flows 1.3. This page updates itself until it is done."
    ]
    refresh = shown.select_one("meta[http-equiv=refresh]")
    assert refresh is not None and refresh["content"] == f"5; url={PACKAGE}?refreshed=1"
    assert no_wait == ["1.3"]


def test_an_install_refused_leaves_the_version_published(site: Site, client: TestClient, file: PackageFile):
    send(client, file.path.read_bytes())
    withdraw(site.store, operator(site.context), "shop-flows", "1.3")

    status, said = alert_of(send(client, file.path.read_bytes(), installs=True))

    assert status == 409
    assert said.startswith("shop-flows 1.3 is published, but not installed: shop-flows 1.3 is withdrawn. ")
    assert ("1.3",) in kept(site)


# -- refused by the registry -------------------------------------------------------------------


NO_ZIP = (
    "The file is not a package file: it is not a zip archive. "
    "Build the package file again with fcon build, then publish it."
)


def test_a_file_that_is_no_package_is_refused_in_the_form(site: Site, client: TestClient):
    answer = send(client, b"no zip", installs=True, name="<b>x</b>.fcon")

    assert alert_of(answer) == (422, NO_ZIP)
    form = form_of(soup(answer.text), "Publish")
    assert [each["name"] for each in form.select("input[checked]")] == ["install"]
    assert "<b>x" not in answer.text and "&lt;b&gt;x" not in answer.text
    assert kept(site) == []


def test_another_file_under_a_published_number_is_refused(client: TestClient, file: PackageFile, tmp_path: Path):
    send(client, file.path.read_bytes())

    answer = send(client, a_package_file(tmp_path / "again", flow_code=b"changed").path.read_bytes())

    assert answer.status_code == 409
    assert "shop-flows 1.3 is already published with another checksum" in alert_of(answer)[1]


@pytest.mark.parametrize(
    ("change", "status", "said"),
    [
        (LimitsChange(quota_bytes=100), 413, "the registry's quota of 100 bytes is used up"),
        (LimitsChange(file_bytes=100), 413, "a file may have at most 100 bytes"),
    ],
    ids=["quota", "just-over-the-cap"],
)
def test_a_file_over_a_limit_is_refused(
    site: Site, client: TestClient, file: PackageFile, change: LimitsChange, status: int, said: str
):
    limit(site, change)

    answer = send(client, file.path.read_bytes())

    assert answer.status_code == status
    assert said.lower() in alert_of(answer)[1].lower()
    assert kept(site) == []


def test_publishes_over_the_hour_s_rate_are_refused(site: Site, client: TestClient, file: PackageFile):
    limit(site, LimitsChange(publishes_per_hour=1))
    send(client, file.path.read_bytes())

    answer = send(client, file.path.read_bytes())

    assert answer.status_code == 429
    assert "The user may publish 1 versions an hour" in alert_of(answer)[1]


def test_a_file_sent_twice_at_once_is_published_once(site: Site, client: TestClient, file: PackageFile):
    data = file.path.read_bytes()

    with ThreadPoolExecutor(2) as presses:
        sent = [presses.submit(send, client, data) for _ in range(2)]

    assert sorted(each.result().headers["location"] for each in sent) == [
        f"{PACKAGE}?already=1.3",
        f"{PACKAGE}?published=1.3",
    ]
    assert len(kept(site)) == 2  # the version and its file


def test_a_publish_that_never_ends_is_not_waited_for_without_end(
    client: TestClient, file: PackageFile, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(package_pages, "PUBLISH_WITHIN_S", 0.01)

    with package_pages._publishing:  # pyright: ignore[reportPrivateUsage]  # another request's publish
        answer = send(client, file.path.read_bytes())

    assert alert_of(answer) == (503, "Other files are being uploaded: try again in a few minutes.")


@pytest.mark.parametrize("error", [ChangedBySomeoneElseError, AlreadyExistsError])
def test_a_version_the_command_line_is_publishing_is_refused(
    client: TestClient, file: PackageFile, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
):
    def changed(*_: object) -> None:
        raise error

    monkeypatch.setattr("fcon_server.package_pages.publish_file", changed)

    assert alert_of(send(client, file.path.read_bytes())) == (
        409,
        "Another publish of this version was running at the same time: publish the file again.",
    )


# -- refused before it is published ------------------------------------------------------------


def test_a_viewer_s_file_is_refused_unread(site: Site, file: PackageFile, temporary_files: list[Any]):
    with signed_in(site, "vera") as viewer:
        answer = send(viewer, file.path.read_bytes())

    assert (answer.status_code, words(soup(answer.text), "h1")) == (403, ["Not allowed"])
    assert (temporary_files, kept(site)) == ([], [])
    assert site.audited("fcon.tenant")[-1][1:] == ("refused", "not allowed to publish package versions")


@pytest.mark.parametrize("sent", ["wrong", "none", "after-the-file"])
def test_a_form_without_its_token_first_is_refused(site: Site, client: TestClient, file: PackageFile, sent: str):
    one = ("file", AFile("a.fcon", file.path.read_bytes()))
    fields = {
        "wrong": [("csrf_token", "guessed"), one],
        "none": [one],
        "after-the-file": [one, ("csrf_token", token_of(client))],
    }[sent]

    answer = client.post(PACKAGES, content=form_parts(fields), headers={"content-type": FORM_TYPE})

    assert (answer.status_code, words(soup(answer.text), "h1")) == (403, ["This form has expired"])
    assert kept(site) == []


def test_a_form_from_another_site_is_refused(site: Site, client: TestClient, file: PackageFile):
    body = form_parts([("csrf_token", token_of(client)), ("file", AFile("a.fcon", file.path.read_bytes()))])
    headers = {"content-type": FORM_TYPE, "origin": "https://elsewhere.invalid"}

    assert client.post(PACKAGES, content=body, headers=headers).status_code == 403
    assert kept(site) == []


def test_a_file_sent_to_another_page_is_refused(client: TestClient, file: PackageFile):
    body = form_parts([("csrf_token", token_of(client)), ("file", AFile("a.fcon", file.path.read_bytes()))])

    answer = client.post(f"{PACKAGE}/versions/1.3/install", content=body, headers={"content-type": FORM_TYPE})

    assert (answer.status_code, words(soup(answer.text), "h1")) == (403, ["This form has expired"])


@pytest.mark.parametrize("path", ["/sign-in", "/sign-out", "/users", "/api/v1/check"])
@pytest.mark.parametrize(
    "content_type", [FORM_TYPE, " Multipart/Form-Data" + FORM_TYPE.removeprefix("multipart/form-data")]
)
def test_a_stranger_s_file_is_refused_unread(site: Site, path: str, content_type: str):
    arriving = Arriving(the_file(b"PK"))
    with signed_in(site) as client:
        client.cookies.clear()

        answer = answer_to(client, path, arriving, content_type)

    assert (answer.status, arriving.taken) == (403, 0)
    assert site.audited("fcon.session")[-1] == (
        "system:anonymous",
        "refused",
        "a file was sent to a page that takes none",
    )


def _a_form_of(size: int) -> list[bytes]:
    """A form of about `size` bytes in many fields, in chunks of 1 MB."""
    return [b"f=" + b"a" * 999_997 + b"&"] * (size // 1_000_000)


def test_a_sign_in_form_over_the_limit_is_told_so(site: Site):
    arriving = Arriving(_a_form_of(30_000_000))
    with signed_in(site) as client:
        client.cookies.clear()

        answer = answer_to(client, "/sign-in", arriving, "application/x-www-form-urlencoded")

    assert (answer.status, arriving.taken) == (413, 2 + THROWN_AWAY // 1_000_000)
    assert site.audited("fcon.session")[-1] == (
        "system:anonymous",
        "refused",
        "the form was larger than any page sends",
    )


@pytest.mark.parametrize("path", ["/sign-out", PACKAGES])
def test_a_signed_in_user_s_form_over_the_limit_is_told_so(site: Site, client: TestClient, path: str):
    arriving = Arriving(_a_form_of(30_000_000))

    answer = answer_to(client, path, arriving, "application/x-www-form-urlencoded")

    assert (answer.status, arriving.taken) == (413, 2 + THROWN_AWAY // 1_000_000)
    assert site.audited("fcon.session")[-1][1:] == ("refused", "the form was larger than any page sends")


def test_a_header_s_token_does_not_lift_a_form_s_limit(client: TestClient):
    headers = {"content-type": "application/x-www-form-urlencoded", "x-csrf-token": token_of(client)}

    answer = client.post("/sign-out", content=b"".join(_a_form_of(2_000_000)), headers=headers)

    assert (answer.status_code, words(soup(answer.text), "h1")) == (413, ["This form is too large"])


def test_a_file_whose_token_is_in_the_header_is_published(client: TestClient, tmp_path: Path):
    file = a_package_file(tmp_path, flow_code=secrets.token_bytes(LARGEST_FORM + 1))
    body = form_parts([("file", AFile("a.fcon", file.path.read_bytes()))])

    answer = client.post(PACKAGES, content=body, headers={"content-type": FORM_TYPE, "x-csrf-token": token_of(client)})

    assert answer.headers["location"] == f"{PACKAGE}?published=1.3"


def test_a_header_s_token_opens_no_other_page_to_a_file(client: TestClient):
    headers = {"content-type": FORM_TYPE, "x-csrf-token": token_of(client)}

    assert client.post("/tokens", content=form_parts([("file", AFile("a", b"x"))]), headers=headers).status_code == 403


@pytest.mark.parametrize(
    "fields", [[], [("file", AFile("", b""))], [("file", "text")]], ids=["no-field", "no-file", "a-text"]
)
def test_a_form_without_a_file_asks_for_one(client: TestClient, fields: list[tuple[str, str | AFile]]):
    body = form_parts([("csrf_token", token_of(client)), *fields])

    assert alert_of(client.post(PACKAGES, content=body, headers={"content-type": FORM_TYPE})) == (400, CHOOSE)


def test_a_form_that_stops_early_is_refused(client: TestClient, temporary_files: list[Any]):
    body = form_parts([("csrf_token", token_of(client)), ("file", AFile("a.fcon", b"PK"))], ends=False)

    assert alert_of(client.post(PACKAGES, content=body, headers={"content-type": FORM_TYPE})) == (400, NOT_WHOLE)
    assert [each.closed for each in temporary_files] == [True]


@pytest.mark.parametrize("content_type", [None, "application/octet-stream"])
def test_what_is_no_form_is_refused(client: TestClient, content_type: str | None):
    headers = {"x-csrf-token": token_of(client)} | ({} if content_type is None else {"content-type": content_type})

    assert alert_of(client.post(PACKAGES, content=b"PK", headers=headers)) == (400, NOT_WHOLE)


# -- while it arrives --------------------------------------------------------------------------


def test_a_file_over_the_cap_is_thrown_away_and_the_browser_told(
    site: Site, client: TestClient, temporary_files: list[Any]
):
    limit(site, LimitsChange(file_bytes=100_000))
    chunks = the_file(*[bytes(20_000)] * 10)

    answer, arriving = by_hand(client, *chunks)

    status, said = answer.status, words(soup(answer.text), "[role=alert]")[0]
    assert (status, "a file may have at most 100 kB" in said) == (413, True)
    assert arriving.taken == len(chunks) + 1  # to its end
    assert ([each.closed for each in temporary_files], kept(site)) == ([True], [])
    assert site.audited("fcon.published_version")[-1][1] == "refused"


def test_a_file_far_over_the_cap_is_read_to_a_limit(site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(uploads, "THROWN_AWAY_BYTES", 100_000)
    limit(site, LimitsChange(file_bytes=100_000))

    answer, arriving = by_hand(client, *the_file(*[bytes(20_000)] * 500))

    assert (answer.status, answer.headers["connection"], arriving.taken < 20) == (413, "close", True)


def test_a_declared_size_is_the_one_a_refusal_names(site: Site, client: TestClient):
    limit(site, LimitsChange(file_bytes=1_000))

    answer = send(client, bytes(200_000))

    assert alert_of(answer)[1].startswith("The file has 200.")


@pytest.mark.parametrize("limit", ["STALLED_AFTER_S", "LONGEST_S"])
def test_an_upload_that_stops_arriving_or_takes_too_long_is_ended(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, temporary_files: list[Any], limit: str
):
    monkeypatch.setattr(uploads, limit, 0.05)

    answer, _ = by_hand(client, *the_file(b"PK")[:1], silent=True)

    assert (answer.status, words(soup(answer.text), "[role=alert]")) == (
        408,
        ["The upload stopped arriving, or took over an hour: publish the file again."],
    )
    assert [each.closed for each in temporary_files] == [True]


def test_a_full_disk_is_said_and_logged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    async def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("starlette.datastructures.UploadFile.write", full)

    answer = send(client, b"PK")

    assert alert_of(answer) == (
        507,
        "The server has no room to receive the file: ask an administrator to free disk space on it.",
    )
    assert "is the disk TMPDIR names full?" in caplog.text


def test_an_upload_cut_off_leaves_one_line_in_the_log(
    site: Site, client: TestClient, caplog: pytest.LogCaptureFixture, temporary_files: list[Any]
):
    by_hand(client, *the_file(b"PK")[:1], cut_off=True)

    lines = [each.getMessage() for each in caplog.records if each.name == "fcon.registry"]
    assert lines == [
        f"tenant {site.context.tenant_id}: an upload of a package file was cut off: it can be published again"
    ]
    assert ([each.closed for each in temporary_files], kept(site)) == ([True], [])


# -- at most two at once -----------------------------------------------------------------------


@pytest.fixture
def places(monkeypatch: pytest.MonkeyPatch) -> BoundedSemaphore:
    """The places to upload, none taken."""
    places = BoundedSemaphore(package_pages.MOST_UPLOADS)
    monkeypatch.setattr(package_pages, "_uploading", places)
    return places


def test_a_third_upload_at_once_is_refused_until_one_ends(
    client: TestClient, file: PackageFile, places: BoundedSemaphore
):
    with places, places:
        refused = send(client, file.path.read_bytes())

    assert alert_of(refused) == (503, "Other files are being uploaded: try again in a few minutes.")
    assert form_of(soup(refused.text), "Publish") is not None
    assert send(client, file.path.read_bytes()).status_code == 303


def _publishes(client: TestClient, _: pytest.MonkeyPatch) -> None:
    """A press that is refused."""
    send(client, b"no zip")


def _breaks(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A press that meets a bug."""

    def broken(*_: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr("fcon_server.package_pages.publish_file", broken)
    with pytest.raises(ZeroDivisionError):
        send(client, b"no zip")


def _is_cut_off(client: TestClient, _: pytest.MonkeyPatch) -> None:
    """An upload cut off."""
    by_hand(client, cut_off=True)


@pytest.mark.parametrize("ends", [_publishes, _breaks, _is_cut_off], ids=["refused", "a-bug", "cut-off"])
def test_an_upload_gives_its_place_back_however_it_ends(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    places: BoundedSemaphore,
    ends: Callable[[TestClient, pytest.MonkeyPatch], None],
    temporary_files: list[Any],
):
    ends(client, monkeypatch)

    assert [places.acquire(blocking=False) for _ in range(3)] == [True, True, False]
    assert all(each.closed for each in temporary_files)
