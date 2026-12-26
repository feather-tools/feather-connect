"""The operations "sales_orders" and "goods_movements": each sale posted once as SAP's document, refused visibly otherwise.

`FakeSap` answers as SAP behind the iFlow's write entry point: a token fetch, a search by
reference, a post numbered in SAP's ranges. Spec: sap-s4-cpi-connector, "A sale is posted as a
sales order" to "A posted sale is changed in SAP"; design decisions 1, 3, 4 and 5.
"""

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import cast

import pytest

from fcon_connector_sap_s4_cpi import package
from fcon_connector_sap_s4_cpi.posting import GoodsMovements, SalesOrders
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcome
from fcon_sdk.core.keys import block_key, change_id
from fcon_sdk.testing.connector_kit import check_resend_after_crash
from fcon_sdk.values import Partition

from .conftest import Call, FakeContext, MakeContext, answer_of, odata_error, refusal

ORDERS = "sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder"
DOCUMENTS = "sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader"
TOKEN = "t0k3n-s3cr3t"
SESSION = "SAP_SESSIONID_ERP1_100=s3ss10n-s3cr3t"
SALE = "INV-000001"
ORDER = {
    "SalesOrderType": "OR",
    "SalesOrganization": "1010",
    "SoldToParty": "10100001",
    "to_Item": [
        {
            "Material": "FG-1001",
            "RequestedQuantity": "2",
            "RequestedQuantityUnit": "PC",
            "to_PricingElement": [
                {"ConditionType": "PPR0", "ConditionRateValue": "340.00", "ConditionCurrency": "INR"}
            ],
        }
    ],
}
ISSUE = {
    "GoodsMovementCode": "03",
    "to_MaterialDocumentItem": [
        {"Material": "FG-1001", "Plant": "1010", "StorageLocation": "101A", "GoodsMovementType": "251"}
    ],
}
FETCHED = answer_of(200, {"d": {"results": []}}, {"X-CSRF-Token": TOKEN, "Set-Cookie": SESSION, "X-Fcon-Source": "sap"})
FILTER = re.compile(r"(\w+) eq '((?:[^']|'')*)'")


@dataclass
class FakeSap:
    """SAP behind the write entry point: the documents posted by entity set, and answers a test puts first."""

    posted: dict[str, list[dict[str, object]]] = field(default_factory=dict[str, list[dict[str, object]]])
    answers: list[WebAnswer] = field(default_factory=list[WebAnswer])

    def __call__(self, call: Call) -> WebAnswer:
        if self.answers:
            return self.answers.pop(0)
        if call.headers.get("X-CSRF-Token") == "Fetch":
            return FETCHED
        if call.method == "GET":
            return self._search(call)
        assert (call.headers["X-CSRF-Token"], call.headers["Cookie"]) == (TOKEN, SESSION)
        return self._post(call)

    def _search(self, call: Call) -> WebAnswer:
        found = FILTER.fullmatch(call.query["$filter"])
        assert found is not None
        name, value = found.group(1), found.group(2).replace("''", "'")
        rows = [one for one in self.posted.get(call.path, []) if one.get(name) == value]
        return answer_of(200, {"d": {"results": rows[: int(call.query["$top"])]}}, {"X-Fcon-Source": "sap"})

    def _post(self, call: Call) -> WebAnswer:
        documents = self.posted.setdefault(call.path, [])
        document = cast(dict[str, object], call.json)
        if call.path == ORDERS:
            document = {**document, "SalesOrder": str(1000000001 + len(documents))}
        else:
            document = {
                **document,
                "MaterialDocumentYear": "2026",
                "MaterialDocument": str(4900000001 + len(documents)),
            }
        documents.append(document)
        return answer_of(201, {"d": document}, {"X-Fcon-Source": "sap"})

    def references(self, path: str, field_name: str) -> list[object]:
        return [one[field_name] for one in self.posted.get(path, [])]


def upsert(
    record: object,
    sale: str = SALE,
    piece: int = 0,
    *,
    dest_ids: Mapping[str, str | None] | None = None,
    maybe_sent: bool = False,
) -> Change:
    given = cast(dict[str, object] | None, record)
    return Change(change_id(sale, piece), "upsert", sale, given, "k", dict(dest_ids or {}), maybe_sent)


def delete(*, dest_ids: Mapping[str, str | None] | None = None, maybe_sent: bool = False) -> Change:
    return Change(change_id(SALE), "delete", SALE, None, "k", dict(dest_ids or {}), maybe_sent)


def block(*changes: Change) -> ChangeBlock:
    return ChangeBlock("d1", 1, Partition({}), "changes", block_key("d1", 1), changes)


@pytest.fixture
def sap() -> FakeSap:
    return FakeSap()


@pytest.fixture
def ctx(context: MakeContext, sap: FakeSap) -> FakeContext:
    return context(sap, name="shop-sales")


def orders() -> SalesOrders:
    return SalesOrders("sales_orders")


def movements() -> GoodsMovements:
    return GoodsMovements("goods_movements")


# -- posted ------------------------------------------------------------------------------


def test_a_sale_posted_as_a_sales_order_is_applied_with_saps_number(ctx: FakeContext):
    outcomes = orders().write(ctx, block(upsert(ORDER)))

    assert outcomes == {f"{SALE}#0": Outcome("applied", dest_id="1000000001")}


def test_the_sales_order_is_posted_as_the_record_with_the_sale_as_its_customer_reference(
    ctx: FakeContext, sap: FakeSap
):
    orders().write(ctx, block(upsert(ORDER)))

    assert sap.posted[ORDERS] == [{**ORDER, "PurchaseOrderByCustomer": SALE, "SalesOrder": "1000000001"}]
    assert {call.entry_point for call in ctx.http.calls} == {"write"}


def test_a_goods_movement_is_applied_with_the_documents_year_and_number(ctx: FakeContext, sap: FakeSap):
    outcomes = movements().write(ctx, block(upsert(ISSUE)))

    assert outcomes == {f"{SALE}#0": Outcome("applied", dest_id="2026/4900000001")}
    assert sap.references(DOCUMENTS, "ReferenceDocument") == [SALE]


def test_a_split_pieces_reference_keeps_its_index(ctx: FakeContext, sap: FakeSap):
    orders().write(ctx, block(upsert(ORDER), upsert(ORDER, piece=1)))

    assert sap.references(ORDERS, "PurchaseOrderByCustomer") == [SALE, f"{SALE}#1"]


def test_the_token_is_fetched_once_for_a_block(ctx: FakeContext):
    orders().write(ctx, block(upsert(ORDER), upsert(ORDER, "INV-000002")))

    assert [call.method for call in ctx.http.calls] == ["GET", "POST", "POST"]


# -- refused before calling SAP ----------------------------------------------------------


def test_a_sale_numbered_beyond_the_reference_is_refused_saying_so(ctx: FakeContext):
    outcomes = movements().write(ctx, block(upsert(ISSUE, "INV-0000000000001")))

    assert outcomes["INV-0000000000001#0"] == Outcome(
        "refused", reason="SAP's reference document holds at most 16 characters: INV-0000000000001 has 17"
    )
    assert ctx.http.calls == []


@pytest.mark.parametrize(
    ("sale", "reason"),
    [
        (" INV-000001", "SAP's customer reference can't hold the sale's id ' INV-000001': blank or padded with spaces"),
        ("INV-000001 ", "SAP's customer reference can't hold the sale's id 'INV-000001 ': blank or padded with spaces"),
        ("INV#1", "the sale's id 'INV#1' holds a #, which the connector keeps for the pieces of a split sale"),
    ],
    ids=["leading-space", "trailing-space", "a-hash"],
)
def test_a_sale_whose_reference_could_not_be_found_again_is_refused(ctx: FakeContext, sale: str, reason: str):
    outcomes = orders().write(ctx, block(upsert(ORDER, sale)))

    assert outcomes[change_id(sale, 0)] == Outcome("refused", reason=reason)
    assert ctx.http.calls == []


def test_a_sale_of_35_characters_fits_the_customer_reference(ctx: FakeContext):
    assert orders().write(ctx, block(upsert(ORDER, "S" * 35)))[f"{'S' * 35}#0"].status == "applied"


def test_a_record_setting_the_reference_itself_is_refused(ctx: FakeContext):
    outcomes = orders().write(ctx, block(upsert({**ORDER, "PurchaseOrderByCustomer": "X"})))

    assert outcomes[f"{SALE}#0"] == Outcome(
        "refused", reason="the record sets PurchaseOrderByCustomer, which the connector sets to the sale's id"
    )


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (None, "the record is not an object"),
        ({"SalesOrderType": "OR"}, "a sales order needs its items in to_Item, one at least"),
        ({**ORDER, "to_Item": []}, "a sales order needs its items in to_Item, one at least"),
        ({**ORDER, "to_Item": {"results": []}}, "a sales order needs its items in to_Item, one at least"),
        ({**ORDER, "to_Item": ["FG-1001"]}, "each item in to_Item must be an object"),
        ({**ORDER, "to_Item": [dict[str, object]()] * 1001}, "a sales order holds at most 1000 items, not 1001"),
        (
            {**ORDER, "to_Item": [{"Material": "FG-1001", "RequestedQuantity": Decimal(2)}]},
            "the record holds a value SAP's JSON can't carry: Object of type Decimal is not JSON serializable",
        ),
        (
            {**ORDER, "to_Item": [{"Material": "FG-1001", "RequestedQuantity": float("nan")}]},
            "the record holds a value SAP's JSON can't carry: Out of range float values are not JSON compliant: nan",
        ),
    ],
    ids=[
        "not-an-object",
        "no-items",
        "empty-items",
        "items-not-a-list",
        "item-not-an-object",
        "too-many-items",
        "not-json",
        "not-a-number",
    ],
)
def test_a_record_the_connector_cannot_post_is_refused_before_calling_sap(
    ctx: FakeContext, record: object, reason: str
):
    outcomes = orders().write(ctx, block(upsert(record)))

    assert outcomes[f"{SALE}#0"] == Outcome("refused", reason=reason)
    assert ctx.http.calls == []


def test_a_posted_sales_later_version_is_refused_naming_saps_number(ctx: FakeContext):
    change = upsert(ORDER, dest_ids={f"{SALE}#0": "1000000001"})

    outcomes = orders().write(ctx, block(change))

    assert outcomes[f"{SALE}#0"] == Outcome(
        "refused", reason="posted as sales order 1000000001: change or cancel it in SAP"
    )
    assert ctx.http.calls == []


def test_a_posted_sales_delete_is_refused_naming_saps_number(ctx: FakeContext):
    outcomes = movements().write(ctx, block(delete(dest_ids={f"{SALE}#0": "2026/4900000001"})))

    assert outcomes[f"{SALE}#0"] == Outcome(
        "refused", reason="posted as material document 2026/4900000001: change or cancel it in SAP"
    )


def test_the_delete_of_a_sale_never_posted_is_already_current(ctx: FakeContext):
    assert orders().write(ctx, block(delete()))[f"{SALE}#0"] == Outcome("already_current")
    assert ctx.http.calls == []


# -- SAP's and CPI's refusals ------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 404, 409, 422])
def test_saps_refusal_of_a_document_refuses_that_change_alone(ctx: FakeContext, sap: FakeSap, status: int):
    refused = refusal(status, odata_error("The material FG-9999 does not exist or is not activated."), "sap")
    sap.answers = [FETCHED, refused]

    outcomes = orders().write(ctx, block(upsert(ORDER, "INV-000002"), upsert(ORDER)))

    assert outcomes == {
        "INV-000002#0": Outcome("refused", reason="The material FG-9999 does not exist or is not activated."),
        f"{SALE}#0": Outcome("applied", dest_id="1000000001"),
    }


def test_saps_message_in_a_refusal_is_cut_to_300_characters(ctx: FakeContext, sap: FakeSap):
    sap.answers = [FETCHED, refusal(400, odata_error("x" * 400), "sap")]

    assert orders().write(ctx, block(upsert(ORDER)))[f"{SALE}#0"].reason == "x" * 300


def test_saps_refusal_without_a_message_gives_its_status(ctx: FakeContext, sap: FakeSap):
    sap.answers = [FETCHED, refusal(400, "", "sap")]

    assert orders().write(ctx, block(upsert(ORDER)))[f"{SALE}#0"].reason == "SAP answered 400"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refusal(403, odata_error("No authorization for API_SALES_ORDER_SRV"), "sap"),
         "SAP refused posting the sales orders: No authorization for API_SALES_ORDER_SRV"),
        (refusal(403, "Forbidden", "cpi"),
         "SAP Integration Suite refused posting the sales orders, because its allow-list does not let the call through"),
        (refusal(400, "Bad request", "cpi"), "SAP Integration Suite refused posting the sales orders: it answered 400"),
        (refusal(412, odata_error("Precondition failed"), "sap"), "SAP refused posting the sales orders: Precondition failed"),
    ],
    ids=["saps-403", "cpis-allow-list", "cpis-400", "saps-other-status"],
)  # fmt: skip
def test_any_other_refusal_fails_the_block(ctx: FakeContext, sap: FakeSap, answer: WebAnswer, reason: str):
    sap.answers = [FETCHED, answer]

    with pytest.raises(Fail) as failed:
        orders().write(ctx, block(upsert(ORDER)))

    assert failed.value.reason == reason


@pytest.mark.parametrize("body", [{"d": {}}, {"d": {"SalesOrder": ""}}, {"d": "1000000001"}, [], "not json"], ids=str)
def test_a_posting_answered_without_saps_number_fails_the_block(ctx: FakeContext, sap: FakeSap, body: object):
    sap.answers = [FETCHED, answer_of(201, body, {"X-Fcon-Source": "sap"})]

    with pytest.raises(Fail, match="the answer to posting the sales orders is not SAP's OData JSON"):
        orders().write(ctx, block(upsert(ORDER)))


# -- searched when maybe sent ------------------------------------------------------------


def test_the_operations_search_first():
    assert SalesOrders.repeat_safe == GoodsMovements.repeat_safe == "search_first"


def test_a_maybe_sent_sale_found_once_is_applied_with_its_number(ctx: FakeContext, sap: FakeSap):
    sap.posted[DOCUMENTS] = [
        {"ReferenceDocument": SALE, "MaterialDocumentYear": "2026", "MaterialDocument": "4900000001"}
    ]

    assert movements().find(ctx, upsert(ISSUE, maybe_sent=True)) == Outcome("applied", dest_id="2026/4900000001")


def test_the_search_asks_the_write_entry_point_for_two_by_the_quoted_reference(ctx: FakeContext):
    orders().find(ctx, upsert(ORDER, "INV-0'1", maybe_sent=True))

    [search] = ctx.http.calls
    assert (search.entry_point, search.path) == ("write", ORDERS)
    assert (search.query["$filter"], search.query["$top"]) == ("PurchaseOrderByCustomer eq 'INV-0''1'", "2")


def test_a_maybe_sent_sale_not_found_was_not_sent(ctx: FakeContext):
    assert orders().find(ctx, upsert(ORDER, maybe_sent=True)) is None


def test_two_documents_found_for_one_sale_fail_the_block_naming_both(ctx: FakeContext, sap: FakeSap):
    sap.posted[ORDERS] = [
        {"PurchaseOrderByCustomer": SALE, "SalesOrder": "1000000001"},
        {"PurchaseOrderByCustomer": SALE, "SalesOrder": "1000000002"},
    ]

    with pytest.raises(Fail) as failed:
        orders().find(ctx, upsert(ORDER, maybe_sent=True))

    assert failed.value.reason == (
        "SAP holds two sales orders for INV-000001, 1000000001 and 1000000002: "
        "remove the one posted twice in SAP, or change its customer reference so it no longer names the sale, then retry"
    )


@pytest.mark.parametrize(
    "change",
    [
        delete(maybe_sent=True),
        upsert(ORDER, maybe_sent=True, dest_ids={f"{SALE}#0": "1000000001"}),
        upsert({"SalesOrderType": "OR"}, maybe_sent=True),
    ],
    ids=["a-delete", "a-sale-posted-before", "a-sale-it-cannot-post"],
)
def test_a_change_the_write_refuses_or_skips_is_not_searched(ctx: FakeContext, change: Change):
    assert orders().find(ctx, change) is None
    assert ctx.http.calls == []


def test_a_found_document_without_its_number_fails(ctx: FakeContext, sap: FakeSap):
    sap.answers = [answer_of(200, {"d": {"results": [{"PurchaseOrderByCustomer": SALE}]}}, {"X-Fcon-Source": "sap"})]

    with pytest.raises(Fail, match="the answer to looking up the sales orders is not SAP's OData JSON"):
        orders().find(ctx, upsert(ORDER, maybe_sent=True))


def test_a_sale_resent_after_a_crash_is_posted_once(ctx: FakeContext, sap: FakeSap):
    sales = [{**ORDER, "Sale": f"INV-00000{n}"} for n in range(1, 5)]

    check_resend_after_crash(
        orders(),
        sales,
        lambda: [str(ref).split("#")[0] for ref in sap.references(ORDERS, "PurchaseOrderByCustomer")],
        key="Sale",
        ctx=ctx,
    )


# -- the package and the logs ------------------------------------------------------------


def test_the_package_offers_the_two_operations_searching_first():
    assert [(each.name, each.destination) for each in package.operations] == [
        ("sales_orders", SalesOrders),
        ("goods_movements", GoodsMovements),
    ]
    assert package.capabilities.repeat_safe == "search_first"


def test_a_block_logs_its_start_with_its_correlation_id(ctx: FakeContext, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.flow.shop-sales"):
        orders().write(ctx, block(upsert(ORDER)))

    correlation_id = ctx.http.calls[0].headers["X-Correlation-Id"]
    assert caplog.messages == [f"posting 1 change(s) to the sales orders, correlation id {correlation_id}"]


def test_no_token_cookie_or_record_value_reaches_a_log_line_or_a_reason(
    ctx: FakeContext, sap: FakeSap, caplog: pytest.LogCaptureFixture
):
    refused = refusal(403, "Forbidden", "cpi")
    sap.answers = [FETCHED, refused]

    with caplog.at_level(logging.DEBUG), pytest.raises(Fail) as failed:
        orders().write(ctx, block(upsert(ORDER)))

    said = json.dumps([caplog.text, failed.value.reason])
    assert not [secret for secret in (TOKEN, "s3ss10n", "10100001", "FG-1001", "340.00") if secret in said]
