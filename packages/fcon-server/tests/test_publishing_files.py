"""Publishing a file given whole, as the dashboard takes one (publish-page-and-roles, design decision 2).

The package, the version and the checksum come from the file itself; a file that names none, or
over the cap, is refused, audited against the tenant and logged once. Everything else is
`publish`'s own (test_registry_publishing.py).
"""

import io
import logging
from pathlib import Path

import pytest
from pages_kit import Site, a_site
from registry_kit import a_package_file, a_zip_declaring_a_large_directory, a_zip_naming_a_member_in_broken_utf_8

from fcon_server.registry.administration import LimitsChange, set_limits
from fcon_server.registry.indexes import Fetching, index_opener
from fcon_server.registry.limits import DEFAULTS
from fcon_server.registry.publishing import Published, Registry
from fcon_server.registry.publishing_files import publish_file, refuse_oversized
from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.users.rights import NotAllowedError, Role

pytestmark = pytest.mark.database
NOT_A_ZIP = "the file is not a package file: it is not a zip archive"


@pytest.fixture
def site(empty_database_url: str) -> Site:
    """A database with nothing published."""
    return a_site(empty_database_url)


def registry_of(site: Site) -> Registry:
    """What a publish needs in the site's environment."""
    return Registry(site.store, "staging", None, Fetching(index_opener()))


def test_a_file_is_published_as_the_package_and_version_it_names(site: Site, tmp_path: Path):
    file = a_package_file(tmp_path)

    with file.path.open("rb") as opened:
        published = publish_file(registry_of(site), site.as_role(Role.OPERATOR), opened, file.length)

    assert published == Published("shop-flows", "1.3", file.checksum, already=False)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"not a zip at all", NOT_A_ZIP),
        (a_zip_declaring_a_large_directory(), "the package file's list of entries is larger than 300,000 bytes"),
        (a_zip_naming_a_member_in_broken_utf_8(), NOT_A_ZIP),
    ],
    ids=["no-zip", "huge-directory", "broken-name"],
)
def test_a_file_that_names_no_package_is_refused_once_on_record(
    site: Site, caplog: pytest.LogCaptureFixture, data: bytes, problem: str
):
    with caplog.at_level(logging.INFO, "fcon.registry"), pytest.raises(PublishRefusedError) as refused:
        publish_file(registry_of(site), site.as_role(Role.OPERATOR), io.BytesIO(data), len(data))

    assert (refused.value.check, refused.value.problem) == ("file", problem)
    assert site.audited("fcon.published_version") == [(site.context.actor, "refused", f"file: {problem}")]
    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.registry"]
    assert f"publish of an uploaded file refused by its file check: {problem}" in line


def test_files_that_name_no_package_count_towards_the_hour_s_publishes(site: Site, tmp_path: Path):
    operator, file = site.as_role(Role.OPERATOR), a_package_file(tmp_path)
    set_limits(site.store, site.as_role(Role.ADMINISTRATOR), LimitsChange(publishes_per_hour=1))
    with pytest.raises(PublishRefusedError):
        publish_file(registry_of(site), operator, io.BytesIO(b"no zip"), 6)

    for data in (file.path.read_bytes(), b"no zip"):
        with pytest.raises(PublishRefusedError) as refused:
            publish_file(registry_of(site), operator, io.BytesIO(data), len(data))
        assert refused.value.check == "rate"


def test_a_file_over_the_cap_that_names_no_package_is_refused_for_its_size(site: Site):
    set_limits(site.store, site.as_role(Role.ADMINISTRATOR), LimitsChange(file_bytes=5))

    with pytest.raises(PublishRefusedError) as refused:
        publish_file(registry_of(site), site.as_role(Role.OPERATOR), io.BytesIO(b"no zip"), 6)

    assert refused.value.check == "size"


def test_a_zip_without_a_manifest_is_refused(site: Site):
    empty_zip = b"PK\x05\x06" + bytes(18)

    with pytest.raises(PublishRefusedError, match=r"holds no manifest\.json"):
        publish_file(registry_of(site), site.as_role(Role.OPERATOR), io.BytesIO(empty_zip), len(empty_zip))


def test_a_viewer_s_file_is_not_read(site: Site):
    with pytest.raises(NotAllowedError):
        publish_file(registry_of(site), site.as_role(Role.VIEWER), io.BytesIO(b"no zip"), 6)

    assert site.audited("fcon.published_version") == []


def test_a_file_over_the_cap_is_refused_on_record(site: Site):
    refused = refuse_oversized(site.store, site.as_role(Role.OPERATOR), 600_000_000, DEFAULTS)

    assert (refused.check, refused.problem) == ("size", "the file has 600 MB, and a file may have at most 500 MB")
    assert site.audited("fcon.published_version") == [(site.context.actor, "refused", f"size: {refused.problem}")]
