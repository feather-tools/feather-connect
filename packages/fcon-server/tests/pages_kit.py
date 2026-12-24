"""The whole app signed in, for the tests of the Packages, Flows and Workers pages, imported by name (pytest's `pythonpath`).

`a_site`: a database upgraded, with an operator "olive" and a viewer "vera". `signed_in`: a client
of the whole app signed in as one of them, which follows no redirect. `page`, `words`, `row` and
`alert_of` read a page; `press` sends one of its forms as a browser does, its hidden fields as
they are.
"""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace

import psycopg
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from httpx2 import Response

from fcon_server.app import create_app
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
PASSWORD = "blue-harbour-lamp"


@dataclass(frozen=True)
class Site:
    """The test's database, its store and the pages' own tenant, as olive, the operator."""

    url: str
    store: Store
    context: Context

    def as_role(self, role: Role) -> Caller:
        """A caller of the services in the pages' tenant."""
        return Caller(self.context, role)

    def audited(self, table: str) -> list[tuple[object, ...]]:
        """Who changed the table's rows, how and why, in order."""
        with psycopg.connect(self.url) as connection:
            return connection.execute(
                "SELECT created_by, action, reason FROM fcon.audit WHERE table_name = %s ORDER BY created_at, id",
                [table],
            ).fetchall()


def a_site(url: str) -> Site:
    """The database at `url` upgraded, with "ann" (administrator), "olive" (operator) and "vera" (viewer)."""
    upgrade(url, SystemClock())
    store = Store(OneConnectionEach(url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-setup")
    admin = Caller(context, Role.ADMINISTRATOR)
    add_user(store, admin, NewUser("ann", PASSWORD))
    olive = add_user(store, admin, NewUser("olive", PASSWORD, Role.OPERATOR))
    add_user(store, admin, NewUser("vera", PASSWORD, Role.VIEWER))
    with psycopg.connect(url) as connection:
        connection.execute("UPDATE fcon.user SET must_choose_password = false")
    return Site(url, store, replace(context, actor=f"user:{olive.id}"))


@contextmanager
def signed_in(
    site: Site, name: str = "olive", *, protected: bool = False, key: EncryptionKey | None = None
) -> Generator[TestClient]:
    """A client of the whole app, its pool open, signed in as `name`, with an encryption key if given; it does not follow redirects."""
    app = create_app(
        site.url,
        keys=KEYS,
        environment="staging",
        protected=protected,
        secure_cookies=False,
        pool_size=2,
        encryption_key=key,
    )
    with TestClient(app, follow_redirects=False) as client:
        token = soup(client.get("/sign-in").text).select_one("input[name=sign_in_token]")
        assert token is not None
        client.post("/sign-in", data={"username": name, "password": PASSWORD, "sign_in_token": str(token["value"])})
        yield client


def soup(html: str) -> BeautifulSoup:
    """The page, without the marks where a name may break: they are no part of its text."""
    return BeautifulSoup(html.replace("<wbr>", ""), "html.parser")


def page(client: TestClient, path: str) -> BeautifulSoup:
    """The page at `path`, which must be there."""
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return soup(answer.text)


def text_of(tag: Tag) -> str:
    """The tag's text, its white space as one space each."""
    return " ".join(tag.get_text(" ", strip=True).split())


def words(shown: BeautifulSoup, selector: str) -> list[str]:
    """The text of each element the selector finds."""
    return [text_of(each) for each in shown.select(selector)]


def row(shown: BeautifulSoup, name: str) -> list[str]:
    """The cells of the first table row whose first cell is `name`."""
    for line in shown.select("tbody tr"):
        cells = [text_of(cell) for cell in line.select(":scope > th, :scope > td")]
        if cells[0] == name:
            return cells
    raise AssertionError(f"no row {name}: {words(shown, 'tbody tr')}")


def fact(shown: BeautifulSoup, name: str) -> str:
    """The value of the fact called `name` in a page's header."""
    for each in shown.select(".facts > div"):
        if each.dt is not None and text_of(each.dt) == name and each.dd is not None:
            return text_of(each.dd)
    raise AssertionError(f"no fact {name}: {words(shown, '.facts')}")


def form_of(shown: BeautifulSoup, button: str) -> Tag:
    """The form whose button reads `button`, the words for a screen reader included."""
    for form in shown.select("main form"):
        pressed = form.select_one("button")
        if pressed is not None and text_of(pressed) == button:
            return form
    raise AssertionError(f"no button {button}: {words(shown, 'main button')}")


def press(client: TestClient, shown: BeautifulSoup, button: str, **typed: str) -> Response:
    """Sends the form of `button` as it is on the page, with the fields `typed` in it."""
    form = form_of(shown, button)
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}
    unknown = set(typed) - set(sent)
    assert not unknown, f"the form has no field {unknown}"
    return client.post(str(form["action"]), data=sent | typed)


def alert_of(answer: Response) -> tuple[int, str]:
    """A refusal's status and the text of its alert."""
    return answer.status_code, " ".join(words(soup(answer.text), "[role=alert]"))
