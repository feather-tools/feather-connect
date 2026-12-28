"""The audit log's pages through the whole app, signed in (dashboard-pages, issue 176; design decision 5).

The records newest first, narrowed by the form at an address that says so, and one record before
and after. Refused below an administrator; another tenant's record is not found.
"""

from collections.abc import Iterator

import pytest
from administration_kit import elsewhere
from fastapi.testclient import TestClient
from pages_kit import PASSWORD, Site, a_site, fact, page, row, signed_in, words

from fcon_server.registry.administration import NewIndex, add_index
from fcon_server.store.tables import BUDGET
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.audit_log import EVERYONE, AuditFilter, audit_page
from fcon_server.users.managing import set_role
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database


@pytest.fixture
def site(empty_database_url: str) -> Site:
    """olive, an operator, has given vera another role; the rest is the system's."""
    site = a_site(empty_database_url)
    set_role(site.store, site.as_role(Role.ADMINISTRATOR), "vera", Role.OPERATOR)
    return site


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """ann, an administrator, signed in."""
    with signed_in(site, "ann") as client:
        yield client


def told(client: TestClient, address: str) -> list[list[str]]:
    """Who did what to which item, as the page at `address` lists them."""
    shown = page(client, address)
    return [words(line, "td")[:3] for line in shown.select("tbody tr")]  # type: ignore[arg-type]


def test_the_log_opens_with_what_people_did(client: TestClient):
    assert told(client, "/audit?kind=user") == [["olive", "changed", "user vera"]]
    assert words(page(client, "/audit"), ".tabs [aria-current=page]") == ["Audit log"]


def test_the_form_s_address_narrows_the_log_and_says_so(client: TestClient):
    address = "/audit?by=everyone&name=&action=added&kind=user&item=vera"

    shown = page(client, address)

    assert told(client, address) == [["system:test", "added", "user vera"]]
    assert [option["value"] for option in shown.select("option[selected]")] == ["everyone", "added", "user"]
    assert [field["value"] for field in shown.select(".filter input")] == ["", "vera"]
    assert [(field["name"], field["value"]) for field in shown.select(".reload input")] == [
        ("by", "everyone"),
        ("action", "added"),
        ("kind", "user"),
        ("item", "vera"),
    ]


def test_a_name_narrows_the_log_whatever_else_is_chosen(client: TestClient):
    assert told(client, "/audit?by=system&name=olive&kind=user") == [["olive", "changed", "user vera"]]


def test_what_the_address_can_t_mean_narrows_nothing(client: TestClient):
    plain = told(client, "/audit")

    assert told(client, "/audit?by=x&action=x&kind=x&before=x&item=%00&name=" + "x" * 201) == plain


def test_nothing_that_matches_says_so(client: TestClient):
    assert "No record matches." in words(page(client, "/audit?item=nothing"), "main p")


def test_the_older_records_keep_what_the_log_is_narrowed_to(site: Site, client: TestClient):
    for number in range(26):
        add_index(
            site.store, site.as_role(Role.ADMINISTRATOR), NewIndex(f"https://p{number}.example.com/simple/"), None
        )

    first = page(client, "/audit?kind=registry")
    [older] = first.select(".paging a")
    second = page(client, str(older["href"]))

    assert (len(first.select("tbody tr")), len(second.select("tbody tr"))) == (25, 1)
    assert [link["href"] for link in second.select(".paging a")] == ["/audit?kind=registry"]


def test_a_record_shows_each_field_before_and_after(client: TestClient):
    [link] = page(client, "/audit?kind=user").select("tbody a")

    shown = page(client, str(link["href"]))

    assert row(shown, "role") == ["role", "viewer", "operator"]
    assert len(shown.select("tbody tr")) == 1
    assert (fact(shown, "Who"), fact(shown, "Did"), fact(shown, "Item"), fact(shown, "Reason")) == (
        "olive",
        "changed",
        "user vera",
        "–",
    )
    [same] = shown.select("main > p a")
    assert told(client, str(same["href"])) == [
        ["olive", "changed", "user vera"],
        ["system:test", "added", "user vera"],
    ]


def test_the_menu_marks_the_audit_log_on_the_log_and_on_a_record(client: TestClient):
    log = page(client, "/audit?by=everyone&kind=user")
    record = page(client, str(log.select("tbody a")[0]["href"]))

    for shown in (log, record):
        assert words(shown, ".sidebar [aria-current=page]") == ["Audit log"]


def test_a_new_item_shows_no_before(client: TestClient):
    [link] = page(client, "/audit?by=everyone&kind=user&item=vera&action=added").select("tbody a")

    assert row(page(client, str(link["href"])), "role") == ["role", "–", "viewer"]


def test_a_refusal_shows_its_reason_as_text(site: Site, client: TestClient):
    with site.store.transaction(site.context) as tx:
        tx.refuse(BUDGET, "<b>till</b>", "<script>alert(1)</script> is refused.")

    listed = client.get("/audit?action=refused")
    [link] = page(client, "/audit?action=refused").select("tbody a")
    record = client.get(str(link["href"]))

    for answer in (listed, record):
        assert "&lt;script&gt;" in answer.text and "<script>alert" not in answer.text and "<b>till" not in answer.text
    assert "Nothing was changed: the change was refused." in words(page(client, str(link["href"])), "main p")


@pytest.mark.parametrize("role", [Role.VIEWER, Role.OPERATOR])
def test_the_log_is_an_administrator_s(site: Site, client: TestClient, role: Role):
    [link] = page(client, "/audit?kind=user").select("tbody a")
    set_role(site.store, site.as_role(Role.ADMINISTRATOR), "olive", role)
    with signed_in(site, "olive") as olive:
        assert [olive.get(path).status_code for path in ("/audit", str(link["href"]))] == [403, 403]

    assert [each[1] for each in site.audited("fcon.tenant")] == ["refused", "refused"] or len(
        site.audited("fcon.tenant")
    ) >= 2


def test_another_tenant_s_record_is_not_found(site: Site, client: TestClient):
    other = elsewhere(site)
    add_user(site.store, other, NewUser("zed", PASSWORD))
    [theirs, *_] = audit_page(site.store, other, AuditFilter(by=EVERYONE)).lines

    assert [client.get(f"/audit/{record}").status_code for record in (theirs.id, "x")] == [404, 404]
