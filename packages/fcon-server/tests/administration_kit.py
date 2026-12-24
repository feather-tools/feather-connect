"""What the tests of the Administration pages share: sending a form whole, as a browser does; another tenant."""

from dataclasses import replace

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from httpx2 import Response
from pages_kit import Site, form_of

from fcon_server.store.tables import TENANT
from fcon_server.users.rights import Caller, Role


def send(client: TestClient, shown: BeautifulSoup, button: str, **typed: str) -> Response:
    """Sends the form of `button` with the fields `typed` in it: a list's chosen option, and only the boxes ticked."""
    form = form_of(shown, button)
    sent: dict[str, str] = {}
    known: set[str] = set()
    for each in form.select("input, select"):
        name = str(each["name"])
        known.add(name)
        if each.name == "select":
            chosen = each.select_one("option[selected]") or each.select_one("option")
            if chosen is not None:
                sent[name] = str(chosen["value"])
        elif each.get("type") != "checkbox" or each.has_attr("checked"):
            sent[name] = str(each.get("value", ""))
    unknown = set(typed) - known
    assert not unknown, f"the form has no field {unknown}"
    return client.post(str(form["action"]), data=sent | typed)


def elsewhere(site: Site) -> Caller:
    """An administrator of another tenant in the same database."""
    context = replace(site.context, tenant_id="elsewhere", actor="system:test")
    with site.store.transaction(context) as tx:
        tx.insert(TENANT, {"kind": "production"})
    return Caller(context, Role.ADMINISTRATOR)
