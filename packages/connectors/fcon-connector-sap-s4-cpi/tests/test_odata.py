"""The OData client: every call through the read entry point, checked against the allow-list, and who refused it.

Spec: sap-s4-cpi-connector, "Reads go only through the read entry point" and "A refused read
says who refused it"; design decisions 1, 3, 4 and 5; design.md, Threats (SAP's answers are
outside input).
"""

import uuid

import pytest

from fcon_connector_sap_s4_cpi.odata import ODataClient
from fcon_sdk.changes import Fail

from .conftest import READ_ENTRY, MakeContext, answer_of, odata, odata_error, refusal

PRODUCTS = "sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
READING = "reading the products"


def test_a_read_goes_to_the_read_entry_point_under_the_base_address(context: MakeContext):
    ctx = context(lambda _: odata([]), base_url="https://tenant.it-cpi.example.test/")

    ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})

    assert [call.url.split("?")[0] for call in ctx.http.calls] == [READ_ENTRY + PRODUCTS]


def test_a_read_asks_for_json(context: MakeContext):
    ctx = context(lambda _: odata([]))

    ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})

    assert (ctx.http.calls[0].method, ctx.http.calls[0].headers["Accept"]) == ("GET", "application/json")
    assert ctx.http.calls[0].query["$format"] == "json"


def test_a_read_names_the_dataset_reading_as_its_source(context: MakeContext):
    ctx = context(lambda _: odata([]), name="shop-products")

    ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})

    assert ctx.http.calls[0].headers["X-Fcon-Source"] == "shop-products"


def test_every_call_of_one_read_carries_the_same_new_correlation_id(context: MakeContext):
    ctx = context(lambda _: odata([]))
    client = ODataClient(ctx, READING)

    client.rows(PRODUCTS, {"$top": "200"})
    client.rows(PRODUCTS, {"$top": "200"})

    ids = {call.headers["X-Correlation-Id"] for call in ctx.http.calls}
    assert ids == {client.correlation_id} and uuid.UUID(client.correlation_id).version == 4


def test_two_reads_carry_two_correlation_ids(context: MakeContext):
    ctx = context(lambda _: odata([]))

    assert ODataClient(ctx, READING).correlation_id != ODataClient(ctx, READING).correlation_id


def test_a_call_off_the_allow_list_fails_before_it_is_sent(context: MakeContext):
    ctx = context(lambda _: odata([]))

    with pytest.raises(Fail, match="the package's allow-list does not let GET sap/opu/odata/sap/API_SALES_ORDER_SRV"):
        ODataClient(ctx, READING).rows("sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder", {})

    assert ctx.http.calls == []


def test_a_query_option_is_sent_encoded_and_read_back_as_given(context: MakeContext):
    ctx = context(lambda _: odata([]))
    wanted = "ConditionType eq 'PPR0' and Material eq 'O''Brien & Sons'"

    ODataClient(ctx, READING).rows(PRODUCTS, {"$filter": wanted})

    assert ctx.http.calls[0].query["$filter"] == wanted and " " not in ctx.http.calls[0].url


def test_an_encoded_slash_in_a_path_fails_before_it_is_sent(context: MakeContext):
    ctx = context(lambda _: odata([]))

    with pytest.raises(Fail, match="the package's allow-list does not let GET"):
        ODataClient(ctx, READING).get(f"{PRODUCTS}%2F..%2F..%2FAPI_BUSINESS_PARTNER%2FA_BusinessPartner")

    assert ctx.http.calls == []


def test_the_rows_of_a_query_follow_saps_next_page(context: MakeContext):
    pages = {
        None: odata([{"Product": "FG-1001"}], next_url=f"https://s4.example.internal/{PRODUCTS}?$skiptoken=1"),
        "1": odata([{"Product": "FG-1002"}]),
    }
    ctx = context(lambda call: pages[call.query.get("$skiptoken")])

    rows = ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})

    assert [row["Product"] for row in rows] == ["FG-1001", "FG-1002"]
    assert ctx.http.calls[1].url == f"{READ_ENTRY}{PRODUCTS}?$skiptoken=1"


def test_a_next_page_outside_saps_odata_services_fails(context: MakeContext):
    ctx = context(lambda _: odata([{"Product": "FG-1001"}], next_url="https://elsewhere.example.test/next"))

    with pytest.raises(Fail, match="SAP gave a next page outside its OData services, reading the products"):
        ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})


def test_a_next_page_off_the_allow_list_fails_without_repeating_it(context: MakeContext):
    elsewhere = f"https://s4.example.internal/{PRODUCTS}('FG-1001')"
    ctx = context(lambda _: odata([{"Product": "FG-1001"}], next_url=elsewhere))

    with pytest.raises(Fail) as refused:
        ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})

    assert refused.value.reason == "SAP gave a next page outside its OData services, reading the products"
    assert len(ctx.http.calls) == 1


def test_an_empty_page_with_a_next_one_is_not_the_end(context: MakeContext):
    pages = {
        None: odata([], next_url=f"https://s4.example.internal/{PRODUCTS}?$skiptoken=1"),
        "1": odata([{"Product": "FG-1002"}]),
    }
    ctx = context(lambda call: pages[call.query.get("$skiptoken")])

    assert ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"}) == [{"Product": "FG-1002"}]


def test_a_next_page_that_is_not_an_address_fails(context: MakeContext):
    answer = answer_of(200, {"d": {"results": [], "__next": 7}}, {"X-Fcon-Source": "sap"})
    ctx = context(lambda _: answer)

    with pytest.raises(Fail, match="SAP gave a next page outside its OData services, reading the products"):
        ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})


def test_a_next_page_given_before_fails_so_a_read_ends(context: MakeContext):
    ctx = context(lambda _: odata([], next_url=f"https://s4.example.internal/{PRODUCTS}?$skiptoken=1"))

    with pytest.raises(Fail, match="SAP gave the same next page twice, reading the products"):
        ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})


def test_a_page_larger_than_asked_fails(context: MakeContext):
    ctx = context(lambda _: odata([{"Product": "FG-1001"}, {"Product": "FG-1002"}]))

    with pytest.raises(Fail, match="SAP gave more than the 1 rows asked for, reading the products"):
        ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "1"})


@pytest.mark.parametrize(
    "body",
    ["<html>not json</html>", {"value": []}, {"d": {"results": "none"}}, {"d": {"results": [1]}}, '{"d": NaN}'],
    ids=["html", "no-d", "results-not-a-list", "a-row-not-an-object", "nan"],
)
def test_an_answer_that_is_not_odata_json_fails(context: MakeContext, body: object):
    ctx = context(lambda _: answer_of(200, body, {"X-Fcon-Source": "sap"}))

    with pytest.raises(Fail, match="the answer to reading the products is not SAP's OData JSON"):
        ODataClient(ctx, READING).rows(PRODUCTS, {"$top": "200"})


def test_an_integration_layer_not_finding_its_route_is_a_refusal(context: MakeContext):
    ctx = context(lambda _: refusal(404, "no route", "cpi"))

    with pytest.raises(Fail, match="SAP Integration Suite refused reading the products: it answered 404$"):
        ODataClient(ctx, READING).rows(PRODUCTS, {})


def test_the_allow_list_refusing_the_call_names_the_integration_layer(context: MakeContext):
    ctx = context(lambda _: refusal(403, "Forbidden", "cpi"))

    with pytest.raises(Fail) as refused:
        ODataClient(ctx, READING).rows(PRODUCTS, {})

    assert refused.value.reason == (
        "SAP Integration Suite refused reading the products, because its allow-list does not let the call through"
    )


def test_another_refusal_by_the_integration_layer_gives_its_status_alone(context: MakeContext):
    ctx = context(lambda _: refusal(400, "x" * 400, "cpi"))

    with pytest.raises(Fail) as refused:
        ODataClient(ctx, READING).rows(PRODUCTS, {})

    assert refused.value.reason == "SAP Integration Suite refused reading the products: it answered 400"


def test_saps_refusal_gives_saps_message(context: MakeContext):
    ctx = context(lambda _: refusal(403, odata_error("No authorization for API_PRODUCT_SRV"), "sap"))

    with pytest.raises(Fail) as refused:
        ODataClient(ctx, READING).rows(PRODUCTS, {})

    assert refused.value.reason == "SAP refused reading the products: No authorization for API_PRODUCT_SRV"


def test_saps_message_is_cut_to_300_characters(context: MakeContext):
    ctx = context(lambda _: refusal(400, odata_error("m" * 500), "sap"))

    with pytest.raises(Fail) as refused:
        ODataClient(ctx, READING).rows(PRODUCTS, {})

    assert refused.value.reason == "SAP refused reading the products: " + "m" * 300


def test_saps_refusal_without_an_error_object_gives_its_status_alone(context: MakeContext):
    ctx = context(lambda _: refusal(400, "Bad request", "sap"))

    with pytest.raises(Fail, match="SAP refused reading the products: it answered 400$"):
        ODataClient(ctx, READING).rows(PRODUCTS, {})


def test_an_unmarked_odata_error_is_saps(context: MakeContext):
    ctx = context(lambda _: refusal(400, odata_error("Property 'Foo' is invalid"), None))

    with pytest.raises(Fail, match="SAP refused reading the products: Property 'Foo' is invalid"):
        ODataClient(ctx, READING).rows(PRODUCTS, {})


def test_an_unmarked_refusal_without_an_odata_error_is_the_integration_layers(context: MakeContext):
    ctx = context(lambda _: refusal(400, "Bad request", None))

    with pytest.raises(Fail, match="SAP Integration Suite refused reading the products: it answered 400$"):
        ODataClient(ctx, READING).rows(PRODUCTS, {})


def test_an_unmarked_403_is_the_integration_layers_role_check_naming_the_read_role(context: MakeContext):
    ctx = context(lambda _: refusal(403, "Forbidden", None))

    with pytest.raises(Fail) as refused:
        ODataClient(ctx, READING).rows(PRODUCTS, {})

    assert refused.value.reason == (
        "SAP Integration Suite refused reading the products: "
        "the client may not call the iFlow's read entry point, give it the role fcon.read"
    )


def test_an_unmarked_403_on_the_write_entry_point_names_the_write_role(context: MakeContext):
    ctx = context(lambda _: refusal(403, "Forbidden", None))

    with pytest.raises(Fail, match="may not call the iFlow's write entry point, give it the role fcon.write"):
        ODataClient(ctx, "reading the iFlow's write entry point", "write").get("_info")
