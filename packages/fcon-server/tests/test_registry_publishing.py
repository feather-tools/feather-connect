"""Publishing a package version (package-registry, design decisions 3 and 5; spec: package-registry).

The checks run in order (the right, the file's size before reading, the rate, the version number,
the checksum, the quota, the description, the contract, the lock), each refusal naming its check,
audited and logged once. A version is kept with every library its lock pins, fetched from the
tenant's indexes or taken from the file, each checked against its hash. The pure checks run
without a database; the publishes themselves are marked. The indexes are `http.server` threads on
127.0.0.1 (`registry_kit`).
"""

import errno
import hashlib
import io
import logging
import os
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest
from registry_kit import (
    TIDY_DATES,
    FailingBody,
    Index,
    Library,
    PackageFile,
    a_package_file,
    a_zip_declaring_a_large_directory,
    a_zip_naming_a_member_in_broken_utf_8,
    serve,
)

from fcon_sdk.package_file import Manifest
from fcon_server.connections.sealing import EncryptionKey, new_key_text
from fcon_server.registry import publishing
from fcon_server.registry.administration import LimitsChange, NewIndex, add_index, set_limits
from fcon_server.registry.checks import check_address, check_described
from fcon_server.registry.indexes import Fetching, index_opener
from fcon_server.registry.limits import note_attempt
from fcon_server.registry.publishing import KeptLibrary, Published, Registry, Upload, open_package_file, publish
from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.registry.storage import empty_file
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

CHECKSUM = "a" * 64
KEY = EncryptionKey(new_key_text())
MANIFEST = Manifest("shop-flows", "1.3", "The shop's flows.", 1, "shop_flows-1.3-py3-none-any.whl", False, {})


@pytest.mark.parametrize(
    ("package", "version", "checksum", "check"),
    [
        ("Shop-Flows", "1.3", CHECKSUM, "description"),
        ("shop-flows", "", CHECKSUM, "description"),
        ("shop-flows", "1" * 65, CHECKSUM, "description"),
        ("shop-flows", "1.3/x", CHECKSUM, "description"),
        ("shop-flows", "1.3", "A" * 64, "checksum"),
        ("shop-flows", "1.3", "a" * 63, "checksum"),
    ],
    ids=["upper-case-name", "no-version", "long-version", "slash", "upper-case-checksum", "short-checksum"],
)
def test_an_address_a_registry_could_not_keep_is_refused(package: str, version: str, checksum: str, check: str):
    with pytest.raises(PublishRefusedError) as refused:
        check_address(package, version, checksum)

    assert refused.value.check == check


def test_a_plain_address_is_allowed():
    check_address("shop-flows", "1.3", CHECKSUM)


def test_a_file_described_as_its_address_says_is_allowed():
    check_described(MANIFEST, "shop-flows", "1.3", "staging")


def test_a_file_of_another_version_than_its_address_is_refused():
    with pytest.raises(PublishRefusedError, match="the file is shop-flows 1.3, and the address says shop-flows 1.4"):
        check_described(MANIFEST, "shop-flows", "1.4", "staging")


def test_a_stored_file_opens_as_a_zip(tmp_path: Path):
    with a_package_file(tmp_path).path.open("rb") as file, open_package_file(file) as archive:
        assert "manifest.json" in archive.namelist()


class Unreadable(io.RawIOBase):
    """A file whose every read fails, as a disk might."""

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET, /) -> int:
        return 0

    def readinto(self, buffer: object, /) -> int:
        raise OSError(errno.EIO, "input/output error")


@pytest.mark.parametrize(
    ("file", "problem"),
    [
        (
            io.BytesIO(a_zip_declaring_a_large_directory()),
            "the package file's list of entries is larger than 300,000 bytes",
        ),
        (
            io.BytesIO(a_zip_naming_a_member_in_broken_utf_8()),
            "the file is not a package file: it is not a zip archive",
        ),
        (Unreadable(), "the file is not a package file: it is not a zip archive"),
        (io.BytesIO(b"not a zip at all"), "the file is not a package file: it is not a zip archive"),
    ],
    ids=["a-directory-too-large-to-read", "a-name-in-broken-utf-8", "unreadable", "not-a-zip"],
)
def test_a_stored_file_that_will_not_open_as_a_zip_is_refused_as_no_package_file(
    file: io.RawIOBase | io.BufferedIOBase, problem: str
):
    with pytest.raises(PublishRefusedError) as refused:
        open_package_file(file)

    assert (refused.value.check, refused.value.problem) == ("file", problem)


def test_a_file_for_a_newer_flow_library_is_refused_naming_the_environment():
    with pytest.raises(PublishRefusedError, match='not supported by "staging"') as refused:
        check_described(replace(MANIFEST, contract=99), "shop-flows", "1.3", "staging")

    assert refused.value.check == "contract"
    assert refused.value.fix == "Upgrade the server, or build with an older flow library."


# The publishes themselves.


@pytest.fixture
def team_index() -> Iterator[Index]:
    yield from serve(Index({}))


@pytest.fixture
def registry(store: Store) -> Registry:
    return Registry(store, "staging", None, Fetching(index_opener(proxies={}), timeout_s=5))


def administrator(context: Context) -> Caller:
    return Caller(replace(context, actor="system:fcon-registry"), Role.ADMINISTRATOR)


def operator(context: Context) -> Caller:
    return Caller(replace(context, actor="token:ci-publish"), Role.OPERATOR, may_only_publish=True)


def upload_of(file: PackageFile, version: str = "1.3") -> Upload:
    return Upload("shop-flows", version, file.checksum, file.length, file.chunks())


def only_index(store: Store, context: Context, url: str) -> None:
    add_index(store, administrator(context), NewIndex(url), None)


def rows(database_url: str, query: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(query.encode(), [context.tenant_id]).fetchall()


def versions(database_url: str, context: Context) -> list[tuple[object, ...]]:
    return rows(
        database_url, "SELECT version, checksum, state FROM fcon.published_version WHERE tenant_id = %s", context
    )


def libraries(database_url: str, context: Context) -> list[tuple[object, ...]]:
    return rows(
        database_url,
        "SELECT l.name, l.version FROM fcon.package_library l JOIN fcon.published_version_library v"
        " ON v.tenant_id = l.tenant_id AND v.library_sha256 = l.sha256 WHERE l.tenant_id = %s",
        context,
    )


def stored_files(database_url: str, context: Context) -> list[tuple[object, ...]]:
    return rows(database_url, "SELECT sha256 FROM fcon.stored_file WHERE tenant_id = %s ORDER BY 1", context)


def refused_with(registry: Registry, caller: Caller, upload: Upload) -> PublishRefusedError:
    with pytest.raises(PublishRefusedError) as refused:
        publish(registry, caller, upload)
    return refused.value


@pytest.mark.database
def test_a_version_and_its_library_are_kept(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path, database_url: str
):
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES)
    file = a_package_file(tmp_path, libraries=[TIDY_DATES])

    published = publish(registry, operator(tenant), upload_of(file))

    assert published == Published(
        "shop-flows",
        "1.3",
        file.checksum,
        already=False,
        libraries=(KeptLibrary("tidy-dates", "2.1", TIDY_DATES.wheel.filename, "fetched"),),
    )
    assert versions(database_url, tenant) == [("1.3", file.checksum, "published")]
    assert libraries(database_url, tenant) == [("tidy-dates", "2.1")]


@pytest.mark.database
def test_a_library_whose_bytes_were_removed_is_fetched_again(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    """package-install, design decision 7: a withdrawn version's unused library loses its bytes, not its row."""
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES)
    publish(registry, operator(tenant), upload_of(a_package_file(tmp_path / "1.3", libraries=[TIDY_DATES])))
    with registry.store.transaction(tenant) as tx:
        empty_file(tx, TIDY_DATES.wheel.sha256)
    later = a_package_file(tmp_path / "1.4", version="1.4", libraries=[TIDY_DATES])

    published = publish(registry, operator(tenant), upload_of(later, "1.4"))

    assert [each.source for each in published.libraries] == ["fetched"]


@pytest.mark.database
def test_the_library_is_fetched_from_the_teams_index_never_the_locks_address(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES)

    publish(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert [path for path, _ in team_index.asked] == ["/simple/tidy-dates/", f"/files/{TIDY_DATES.wheel.filename}"]


@pytest.mark.database
def test_a_library_that_does_not_match_its_hash_is_refused(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path, database_url: str
):
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES, b"other contents", listed_sha256=TIDY_DATES.wheel.sha256)

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert (refused.check, "tidy-dates 2.1 does not match the hash its lock gives" in refused.problem) == ("lock", True)
    assert (versions(database_url, tenant), stored_files(database_url, tenant)) == ([], [])


@pytest.mark.database
def test_a_library_an_index_lists_with_another_hash_is_refused(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES, listed_sha256="0" * 64)

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert "tidy-dates 2.1 does not match the hash its lock gives" in refused.problem


@pytest.mark.database
def test_a_library_on_no_index_is_refused_naming_it(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    only_index(registry.store, tenant, team_index.url)

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert (refused.check, TIDY_DATES.wheel.filename in refused.problem) == ("lock", True)


@pytest.mark.database
def test_a_library_over_the_file_cap_is_refused(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path, database_url: str
):
    only_index(registry.store, tenant, team_index.url)
    large = Library("tidy-dates", "2.1", bytes(range(256)) * 40)
    team_index.offer(large)
    set_limits(registry.store, administrator(tenant), LimitsChange(file_bytes=5_000))

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[large])))

    assert (refused.check, stored_files(database_url, tenant)) == ("size", [])


@pytest.mark.database
def test_a_library_its_index_lists_but_cannot_give_is_refused(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES)
    del team_index.answers[f"/files/{TIDY_DATES.wheel.filename}"]

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert (refused.check, "answered 404" in refused.problem) == ("index", True)


@pytest.mark.database
def test_the_indexes_are_read_once_for_every_library(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    only_index(registry.store, tenant, team_index.url)
    tidy_numbers = Library("tidy-numbers", "1.0", b"the bytes of tidy-numbers 1.0's wheel")
    team_index.offer(TIDY_DATES)
    team_index.offer(tidy_numbers)

    published = publish(
        registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES, tidy_numbers]))
    )

    assert [library.name for library in published.libraries] == ["tidy-dates", "tidy-numbers"]


@pytest.mark.database
def test_an_index_password_the_server_cannot_open_is_refused(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    add_index(registry.store, administrator(tenant), NewIndex(team_index.url, "ci", "hunter2"), KEY)

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert (refused.check, "FCON_ENCRYPTION_KEY" in refused.problem) == ("index", True)
    assert "hunter2" not in refused.problem + refused.fix


@pytest.mark.database
def test_a_damaged_carried_library_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    file = damaged(a_package_file(tmp_path, libraries=[TIDY_DATES], bundled=True), "libraries/")

    refused = refused_with(registry, operator(tenant), upload_of(file))

    assert (refused.check, "damaged" in refused.problem) == ("file", True)


@pytest.mark.database
def test_a_file_with_no_manifest_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    with zipfile.ZipFile(tmp_path / "empty.fcon", "w") as archive:
        archive.writestr("hello.txt", "no manifest here")
    file = PackageFile(tmp_path / "empty.fcon", hashlib.sha256((tmp_path / "empty.fcon").read_bytes()).hexdigest())

    refused = refused_with(registry, operator(tenant), upload_of(file))

    assert (refused.check, "manifest.json" in refused.problem) == ("file", True)


@pytest.mark.database
def test_a_bundled_file_needs_no_index(registry: Registry, tenant: Context, free_port: int, tmp_path: Path):
    only_index(registry.store, tenant, f"http://127.0.0.1:{free_port}/simple/")
    file = a_package_file(tmp_path, libraries=[TIDY_DATES], bundled=True)

    published = publish(registry, operator(tenant), upload_of(file))

    assert [library.source for library in published.libraries] == ["bundled"]


@pytest.mark.database
def test_without_its_libraries_the_file_needs_an_index(
    registry: Registry, tenant: Context, free_port: int, tmp_path: Path, database_url: str
):
    only_index(registry.store, tenant, f"http://127.0.0.1:{free_port}/simple/")

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, libraries=[TIDY_DATES])))

    assert (refused.check, "could not be reached" in refused.problem) == ("index", True)
    assert "build the file with its libraries" in refused.fix
    assert versions(database_url, tenant) == []


@pytest.mark.database
def test_a_bundled_library_that_does_not_match_its_hash_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    other = Library("tidy-dates", "2.1", b"other contents")
    file = a_package_file(tmp_path, libraries=[TIDY_DATES], bundled=True, carrying=[other])

    refused = refused_with(registry, operator(tenant), upload_of(file))

    assert (refused.check, "tidy-dates 2.1 does not match the hash its lock gives" in refused.problem) == ("lock", True)


@pytest.mark.database
def test_a_library_kept_already_is_linked_not_fetched_again(
    registry: Registry, tenant: Context, team_index: Index, tmp_path: Path
):
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES)
    publish(registry, operator(tenant), upload_of(a_package_file(tmp_path / "13", libraries=[TIDY_DATES])))
    team_index.asked.clear()

    published = publish(
        registry,
        operator(tenant),
        upload_of(a_package_file(tmp_path / "14", version="1.4", libraries=[TIDY_DATES]), "1.4"),
    )

    assert ([library.source for library in published.libraries], team_index.asked) == (["kept"], [])


@pytest.mark.database
def test_a_library_emptied_by_a_withdraw_before_it_is_linked_refuses_the_publish(
    registry: Registry,
    tenant: Context,
    team_index: Index,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
):
    """A withdraw committed between this publish finding the library kept and linking it: never link it emptied."""
    only_index(registry.store, tenant, team_index.url)
    team_index.offer(TIDY_DATES)
    publish(registry, operator(tenant), upload_of(a_package_file(tmp_path / "13", libraries=[TIDY_DATES])))
    finish = publishing._Attempt._finish  # pyright: ignore[reportPrivateUsage]  # the step the race comes before

    def withdrawn_first(attempt: Any, version: Any, manifest: Any) -> None:
        with registry.store.transaction(tenant) as tx:
            empty_file(tx, TIDY_DATES.wheel.sha256)
        finish(attempt, version, manifest)

    monkeypatch.setattr(publishing._Attempt, "_finish", withdrawn_first)  # pyright: ignore[reportPrivateUsage]

    refused = refused_with(
        registry,
        operator(tenant),
        upload_of(a_package_file(tmp_path / "14", version="1.4", libraries=[TIDY_DATES]), "1.4"),
    )

    assert (refused.check, refused.fix) == ("lock", "Publish it again.")
    assert [each[0] for each in versions(database_url, tenant)] == ["1.3"]


@pytest.mark.database
def test_a_file_for_a_newer_flow_library_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, contract=99)))

    assert refused.check == "contract"


@pytest.mark.database
def test_a_file_of_another_version_than_its_address_is_refused_and_not_kept(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    file = a_package_file(tmp_path, version="1.4")

    refused = refused_with(registry, operator(tenant), upload_of(file, "1.3"))

    assert (refused.check, versions(database_url, tenant)) == ("description", [])


@pytest.mark.database
def test_a_file_that_is_not_a_package_file_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    (tmp_path / "not.fcon").write_bytes(b"not a zip at all")
    file = PackageFile(tmp_path / "not.fcon", hashlib.sha256(b"not a zip at all").hexdigest())

    refused = refused_with(registry, operator(tenant), upload_of(file))

    assert refused.check == "file"


@pytest.mark.database
def test_another_file_under_the_same_number_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    publish(registry, operator(tenant), upload_of(a_package_file(tmp_path / "first")))

    changed = a_package_file(tmp_path / "again", flow_code=b"the flow, changed")
    refused = refused_with(registry, operator(tenant), upload_of(changed))

    assert (refused.check, refused.problem) == ("version", "shop-flows 1.3 is already published with another checksum")
    assert refused.fix.startswith("Raise the version")


@pytest.mark.database
def test_the_same_file_again_is_already_published(registry: Registry, tenant: Context, tmp_path: Path):
    file = a_package_file(tmp_path)
    publish(registry, operator(tenant), upload_of(file))

    again = publish(registry, operator(tenant), upload_of(file))

    assert (again.already, again.checksum) == (True, file.checksum)


@pytest.mark.database
def test_a_cut_off_upload_leaves_an_incomplete_version(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    file = a_package_file(tmp_path, flow_code=bytes(range(256)) * 400)

    def cut_off() -> Iterator[bytes]:
        yield next(file.chunks(1_000))
        raise ConnectionResetError("the client went away")

    with pytest.raises(ConnectionResetError):
        publish(registry, operator(tenant), Upload("shop-flows", "1.3", file.checksum, file.length, cut_off()))

    assert versions(database_url, tenant) == [("1.3", file.checksum, "incomplete")]


@pytest.mark.database
def test_a_cut_off_upload_can_simply_be_repeated(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    file = a_package_file(tmp_path)

    with pytest.raises(ConnectionResetError):
        publish(
            registry,
            operator(tenant),
            Upload("shop-flows", "1.3", file.checksum, file.length, FailingBody(ConnectionResetError("gone"))),
        )
    publish(registry, operator(tenant), upload_of(file))

    assert versions(database_url, tenant) == [("1.3", file.checksum, "published")]


@pytest.mark.database
def test_a_cut_off_upload_repeated_counts_its_kept_bytes_once_against_the_quota(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    """The first try kept a whole chunk: the repeat needs room for the file once, not that chunk and the file."""
    file = a_package_file(tmp_path, flow_code=os.urandom(1_500_000))
    set_limits(registry.store, administrator(tenant), LimitsChange(quota_bytes=file.length + 500_000))

    def cut_off() -> Iterator[bytes]:
        yield next(file.chunks(1_200_000))
        raise ConnectionResetError("the client went away")

    with pytest.raises(ConnectionResetError):
        publish(registry, operator(tenant), Upload("shop-flows", "1.3", file.checksum, file.length, cut_off()))
    publish(registry, operator(tenant), upload_of(file))

    assert versions(database_url, tenant) == [("1.3", file.checksum, "published")]


@pytest.mark.database
def test_a_body_that_is_not_the_checksums_file_is_refused(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    file = a_package_file(tmp_path)

    refused = refused_with(
        registry, operator(tenant), Upload("shop-flows", "1.3", "b" * 64, file.length, file.chunks())
    )

    assert (refused.check, versions(database_url, tenant), stored_files(database_url, tenant)) == ("checksum", [], [])


@pytest.mark.database
def test_a_body_shorter_than_its_length_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    file = a_package_file(tmp_path)

    refused = refused_with(registry, operator(tenant), replace(upload_of(file), length=file.length + 1))

    assert refused.check == "checksum"


@pytest.mark.database
def test_a_file_over_the_cap_is_refused_before_a_byte_is_read(registry: Registry, tenant: Context):
    refused = refused_with(
        registry,
        operator(tenant),
        Upload("shop-flows", "1.3", CHECKSUM, 500_000_001, FailingBody(AssertionError("read"))),
    )

    assert refused.check == "size"


@pytest.mark.database
def test_a_body_longer_than_its_length_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    file = a_package_file(tmp_path)

    refused = refused_with(registry, operator(tenant), replace(upload_of(file), length=file.length - 1))

    assert refused.check == "size"


@pytest.mark.database
def test_a_tokens_twenty_first_publish_in_an_hour_is_refused(registry: Registry, tenant: Context, tmp_path: Path):
    for _ in range(20):
        with registry.store.transaction(operator(tenant).context) as tx:
            note_attempt(tx)

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path)))

    assert (refused.check, refused.problem.startswith("the token may publish 20 versions an hour")) == ("rate", True)


@pytest.mark.database
def test_two_publishes_at_once_cannot_both_take_the_last_one_of_the_hour(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    """Another publish has counted 19 and noted its attempt, not yet committed: this one must wait and count 20."""
    set_limits(registry.store, administrator(tenant), LimitsChange(publishes_per_hour=20))
    for _ in range(19):
        with registry.store.transaction(operator(tenant).context) as tx:
            note_attempt(tx)
    file = a_package_file(tmp_path)
    outcome: list[PublishRefusedError | None] = []

    def published() -> None:
        try:
            publish(registry, operator(tenant), upload_of(file))
            outcome.append(None)
        except PublishRefusedError as err:
            outcome.append(err)

    with psycopg.connect(database_url) as other:
        other.execute("SELECT * FROM fcon.registry_limit WHERE tenant_id = %s FOR UPDATE", [tenant.tenant_id])
        other.execute(
            "INSERT INTO fcon.publish_attempt (tenant_id, id, created_at, created_by)"
            " VALUES (%s, gen_random_uuid(), now(), 'token:ci-publish')",
            [tenant.tenant_id],
        )
        thread = threading.Thread(target=published)
        thread.start()
        time.sleep(0.5)  # this publish, not waiting, would have counted 19 by now
        other.commit()
    thread.join(30)

    assert len(outcome) == 1 and outcome[0] is not None and outcome[0].check == "rate"


@pytest.mark.database
def test_refused_and_cut_off_publishes_count_toward_the_rate(registry: Registry, tenant: Context, tmp_path: Path):
    set_limits(registry.store, administrator(tenant), LimitsChange(publishes_per_hour=2))
    file = a_package_file(tmp_path)
    refused_with(registry, operator(tenant), replace(upload_of(file), checksum="0" * 64))
    with pytest.raises(ConnectionResetError):
        publish(registry, operator(tenant), replace(upload_of(file), body=FailingBody(ConnectionResetError("gone"))))

    refused = refused_with(registry, operator(tenant), upload_of(file))

    assert refused.check == "rate"


@pytest.mark.database
def test_a_file_that_would_not_fit_the_quota_is_refused_before_it_is_read(
    registry: Registry, tenant: Context, database_url: str
):
    set_limits(registry.store, administrator(tenant), LimitsChange(quota_bytes=100))

    refused = refused_with(
        registry, operator(tenant), Upload("shop-flows", "1.3", CHECKSUM, 101, FailingBody(AssertionError("read")))
    )

    assert (refused.check, stored_files(database_url, tenant)) == ("quota", [])


@pytest.mark.database
def test_a_full_registry_refuses_a_new_version(registry: Registry, tenant: Context, tmp_path: Path, database_url: str):
    set_limits(registry.store, administrator(tenant), LimitsChange(quota_bytes=100))

    refused = refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path)))

    assert (refused.check, "an administrator can raise it" in refused.fix) == ("quota", True)
    assert (versions(database_url, tenant), stored_files(database_url, tenant)) == ([], [])


@pytest.mark.database
def test_a_viewer_cannot_publish(registry: Registry, tenant: Context, tmp_path: Path):
    with pytest.raises(NotAllowedError, match="publish"):
        publish(registry, Caller(tenant, Role.VIEWER), upload_of(a_package_file(tmp_path)))


@pytest.mark.database
def test_the_audit_log_names_the_publishing_token(
    registry: Registry, tenant: Context, tmp_path: Path, database_url: str
):
    file = a_package_file(tmp_path)

    publish(registry, operator(tenant), upload_of(file))

    audited = rows(
        database_url,
        "SELECT after ->> 'version', after ->> 'checksum', created_by FROM fcon.audit WHERE tenant_id = %s"
        " AND table_name = 'fcon.published_version' AND after ->> 'state' = 'published'",
        tenant,
    )
    assert audited == [("1.3", file.checksum, "token:ci-publish")]


@pytest.mark.database
def test_a_refusal_is_audited_with_its_check(registry: Registry, tenant: Context, tmp_path: Path, database_url: str):
    refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, contract=99)))

    audited = rows(
        database_url,
        "SELECT row_key, reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'",
        tenant,
    )
    assert [(key, str(reason).split(":")[0]) for key, reason in audited] == [("shop-flows/1.3", "contract")]


@pytest.mark.database
def test_a_refusal_is_logged_once_under_the_registrys_logger(
    registry: Registry, tenant: Context, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="fcon.registry")

    refused_with(registry, operator(tenant), upload_of(a_package_file(tmp_path, contract=99)))

    [line] = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert all(part in line for part in (tenant.tenant_id, "shop-flows 1.3", "contract", tenant.request_id))


@pytest.mark.database
def test_the_same_file_published_by_two_tenants_is_kept_twice(
    registry: Registry, tenant: Context, new_tenant: Callable[[], Context], tmp_path: Path, database_url: str
):
    other = new_tenant()
    file = a_package_file(tmp_path)

    publish(registry, operator(tenant), upload_of(file))
    publish(registry, operator(other), upload_of(file))

    assert stored_files(database_url, tenant) == stored_files(database_url, other) == [(file.checksum,)]


def damaged(file: PackageFile, member: str) -> PackageFile:
    """The package file with a byte of the member whose name starts with `member` changed, and its new checksum."""
    data = bytearray(file.path.read_bytes())
    with zipfile.ZipFile(file.path) as archive:
        info = next(each for each in archive.infolist() if each.filename.startswith(member))
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    data[start + info.compress_size // 2] ^= 0xFF
    file.path.write_bytes(bytes(data))
    return PackageFile(file.path, hashlib.sha256(bytes(data)).hexdigest())
