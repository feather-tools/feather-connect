"""A simulated ERP 1 reached through an integration layer, a module of the simulator (issue 132).

`system()` is the entry point `erp-1` (group `fcon_simulator.systems`): it reads the module's
own settings, the hub's webhook address and secret, from the environment and declares the system:
its products and prices (kinds.py), the sales orders and material documents programs post,
their items and a sales order item's prices (documents.py), its starting set, its routes (iflows.py) with the webhook listening
(webhook.py), its own failure scenarios (iflows.py, writes.py, info.py), its answers to the common
ones in the ERP's error format, and openapi.json, the description of every call it answers (kept
in step by a test). Design: openspec/changes/erp-simulator/design.md, and connector-sap-s4-cpi's (issue 124).
"""

import os
from collections.abc import Mapping
from importlib.resources import files

from fastapi import APIRouter

from fcon_simulator.erp.documents import (
    MATERIAL_DOCUMENT_ITEMS,
    MATERIAL_DOCUMENTS,
    SALES_ORDER_ITEM_PRICES,
    SALES_ORDER_ITEMS,
    SALES_ORDERS,
)
from fcon_simulator.erp.iflows import ALLOW_LIST_REFUSED, ANSWER_LOST, ANSWERED_BY, ERP, ERP_REFUSES_PRODUCTS, routes
from fcon_simulator.erp.info import OLD_IFLOW
from fcon_simulator.erp.kinds import PRICES, PRODUCTS
from fcon_simulator.erp.odata import error_answer
from fcon_simulator.erp.webhook import Send, Webhook, hub_address, post_json, webhook_secret
from fcon_simulator.erp.writes import CSRF_FETCH_FAILED, CSRF_TOKEN_EXPIRED, CSRF_TOKEN_EXPIRED_ONCE, STALE_ETAG
from fcon_simulator.kit import Answer, SimulatedSystem, SystemState

NAME = "erp-1"
TITLE = "ERP 1"
SOURCE_HEADER = "X-Fcon-Source"  # the header naming the flow that calls, shown with each call
RETRY_AFTER_SECONDS = "60"  # what the call limit tells a program to wait


def _odata_answer(status: int, message: str, headers: dict[str, str] | None = None) -> Answer:
    """An answer to a common scenario in the ERP's error format, marked as the ERP's."""
    return lambda: error_answer(status, message, {**(headers or {}), ANSWERED_BY: ERP})


# The common call faults, answered as the ERP answers them (design decision 6).
ANSWERS = {
    "refused-call": _odata_answer(403, "The call was refused."),
    "failed-call": _odata_answer(500, "The system failed to answer the call."),
    "call-limit-reached": _odata_answer(
        429, "Too many calls: try again in 60 seconds.", {"Retry-After": RETRY_AFTER_SECONDS}
    ),
    "sign-in-expired": _odata_answer(401, "The sign-in has expired."),
    "sign-in-refused": _odata_answer(401, "The sign-in was refused."),
}


def system() -> SimulatedSystem:
    """ERP 1, as the entry point gives it to the app, with this process's settings."""
    return erp_system(os.environ)


def erp_system(environ: Mapping[str, str], send: Send = post_json) -> SimulatedSystem:
    """ERP 1 with the settings `environ` gives (the hub's address, the webhook secret), pushing price changes with `send`."""
    webhook = Webhook(hub_address(environ), send, webhook_secret(environ))

    def routes_with_webhook(state: SystemState) -> APIRouter:
        webhook.listen(state)
        return routes(state)

    return SimulatedSystem(
        name=NAME,
        title=TITLE,
        serves=(PRODUCTS, PRICES, SALES_ORDERS, MATERIAL_DOCUMENTS),
        receives=(SALES_ORDER_ITEMS, SALES_ORDER_ITEM_PRICES, MATERIAL_DOCUMENT_ITEMS),
        routes=routes_with_webhook,
        starting_set=files(__package__) / "starting_set.json",
        scenarios=(
            ALLOW_LIST_REFUSED,
            STALE_ETAG,
            CSRF_FETCH_FAILED,
            CSRF_TOKEN_EXPIRED,
            CSRF_TOKEN_EXPIRED_ONCE,
            ANSWER_LOST,
            OLD_IFLOW,
            ERP_REFUSES_PRODUCTS,
        ),
        answers=ANSWERS,
        call_headers=(SOURCE_HEADER,),
        sends_events=True,
        hub_address=webhook.url,
        api_description=files(__package__) / "openapi.json",
    )
