"""Testing an SAP connection: the iFlow's version and allow-list against the package's, then each API's metadata.

On the write side, SAP's security token is fetched instead, on each operation's documents, which
changes nothing. Spec: sap-s4-cpi-connector, "Testing the connection checks the iFlow"; design
decision 8, and sap-s4-cpi-writes' design decision 8. The
package host runs the check once per set side, its logger named `fcon.flow.<side>-side`.
"""

from collections.abc import Mapping, Sequence
from typing import cast

import pytest

from fcon_connector_sap_s4_cpi import package
from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST
from fcon_connector_sap_s4_cpi.checks import check_side
from fcon_connector_sap_s4_cpi.prices import READS as PRICE_READS
from fcon_connector_sap_s4_cpi.products import READS as PRODUCT_READS
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail
from fcon_sdk.connectors import Context

from .conftest import BASE_URL, Call, FakeContext, MakeContext, answer_of, odata_error, refusal

PRODUCT_SERVICE = "sap/opu/odata/sap/API_PRODUCT_SRV/$metadata"


def metadata(sets: Mapping[str, Sequence[str]]) -> str:
    """An API's `$metadata` as SAP's EDMX spells it: each entity set, and its type with its properties and navigations."""
    types = "".join(
        f'<EntityType Name="{name}Type" sap:label="x">'
        + "".join(f'<Property Name="{each}" Type="Edm.String"/>' for each in members)
        + "</EntityType>"
        for name, members in sets.items()
    )
    named = "".join(f'<EntitySet Name="{name}" EntityType="API.{name}Type" sap:label="x"/>' for name in sets)
    return f"<edmx:Edmx>{types}<EntityContainer>{named}</EntityContainer></edmx:Edmx>"


def without(sets: Mapping[str, Sequence[str]], entity_set: str, *members: str) -> dict[str, Sequence[str]]:
    """`sets` with `members` gone from the type of `entity_set`."""
    return {**sets, entity_set: [each for each in sets[entity_set] if each not in members]}


METADATA = metadata({**PRODUCT_READS, **PRICE_READS})


def info(
    version: str = ALLOW_LIST.iflow_version, allow_list: list[str] | None = None, entry_point: str = "read"
) -> WebAnswer:
    """The iFlow's account of itself, as its `_info` answers it."""
    calls = list(ALLOW_LIST.read) if allow_list is None else allow_list
    return answer_of(
        200, {"version": version, "entry_point": entry_point, "allow_list": calls}, {"X-Fcon-Source": "cpi"}
    )


def _iflow(answer_info: WebAnswer):
    def answer(call: Call) -> WebAnswer:
        if call.url.endswith("/_info"):
            return answer_info
        return answer_of(200, METADATA, {"Content-Type": "application/xml", "X-Fcon-Source": "sap"})

    return answer


def _check(ctx: FakeContext) -> None:
    check_side(cast(Context, ctx))


def test_the_package_checks_each_side_with_check_side():
    assert package.check is check_side


def test_the_read_side_reads_the_iflows_account_then_each_apis_metadata(context: MakeContext):
    ctx = context(_iflow(info()), name="read-side")

    _check(ctx)

    assert [call.url for call in ctx.http.calls] == [
        f"{BASE_URL}/http/fcon/read/_info",
        f"{BASE_URL}/http/fcon/read/sap/opu/odata/sap/API_PRODUCT_SRV/$metadata",
        f"{BASE_URL}/http/fcon/read/sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/$metadata",
    ]
    assert [call.headers["Accept"] for call in ctx.http.calls] == ["application/json", *["application/xml"] * 2]


def test_every_call_of_a_check_carries_one_correlation_id(context: MakeContext):
    ctx = context(_iflow(info()), name="read-side")

    _check(ctx)

    assert len({call.headers["X-Correlation-Id"] for call in ctx.http.calls}) == 1


@pytest.mark.parametrize("version", ["1.1.0", "1.1.1", "1.2.0"], ids=["the-same", "a-later-patch", "a-later-minor"])
def test_an_iflow_of_the_packages_major_version_and_no_older_passes(context: MakeContext, version: str):
    _check(context(_iflow(info(version)), name="read-side"))


@pytest.mark.parametrize("version", ["0.9.0", "1.0.0", "2.0.0"], ids=["older", "an-older-minor", "a-later-major"])
def test_an_iflow_of_another_major_version_or_older_is_named(context: MakeContext, version: str):
    ctx = context(_iflow(info(version)), name="read-side")

    with pytest.raises(Fail) as failed:
        _check(ctx)

    assert failed.value.reason == (
        f"the iFlow is version {version} and the package needs 1.1.0: import the archive of this package version"
    )


def test_an_iflow_whose_allow_list_lacks_a_call_of_the_package_names_each(context: MakeContext):
    ctx = context(_iflow(info(allow_list=list(ALLOW_LIST.read[1:-1]))), name="read-side")

    with pytest.raises(Fail) as failed:
        _check(ctx)

    assert failed.value.reason == (
        "the iFlow's read allow-list lacks GET sap/opu/odata/sap/API_PRODUCT_SRV/A_Product, "
        "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/$metadata: import the archive of this package version"
    )


@pytest.mark.parametrize(
    "body",
    [[], {"version": "1.0", "allow_list": []}, {"version": "1.0.0", "allow_list": "all"}, {"allow_list": []}],
    ids=["not-an-object", "a-version-of-two-parts", "allow-list-not-a-list", "no-version"],
)
def test_an_account_the_package_cannot_read_fails(context: MakeContext, body: object):
    ctx = context(_iflow(answer_of(200, body, {"X-Fcon-Source": "cpi"})), name="read-side")

    with pytest.raises(Fail, match="the iFlow's account of itself is not one this package can read"):
        _check(ctx)


def test_saps_refusal_of_an_apis_metadata_gives_saps_message(context: MakeContext):
    def answer(call: Call) -> WebAnswer:
        if call.url.endswith("/_info"):
            return info()
        return refusal(403, odata_error("No authorization for API_PRODUCT_SRV"), "sap")

    with pytest.raises(Fail) as failed:
        _check(context(answer, name="read-side"))

    assert failed.value.reason == (
        "SAP refused reading what API_PRODUCT_SRV holds: No authorization for API_PRODUCT_SRV"
    )


def _write_side(fetch: WebAnswer):
    """The write entry point: its account of itself, then `fetch` to every token fetch."""

    def answer(call: Call) -> WebAnswer:
        if call.url.endswith("/_info"):
            return info(allow_list=list(ALLOW_LIST.write), entry_point="write")
        return fetch

    return answer


TOKEN_FETCHED = answer_of(200, {"d": {"results": []}}, {"X-Fcon-Source": "sap", "X-CSRF-Token": "t0k3n"})


def test_the_write_side_reads_its_account_then_fetches_a_token_on_each_operations_documents(context: MakeContext):
    ctx = context(_write_side(TOKEN_FETCHED), name="write-side")

    _check(ctx)

    assert [(call.method, call.url.split("?")[0], call.headers.get("X-CSRF-Token")) for call in ctx.http.calls] == [
        ("GET", f"{BASE_URL}/http/fcon/write/_info", None),
        ("GET", f"{BASE_URL}/http/fcon/write/sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder", "Fetch"),
        (
            "GET",
            f"{BASE_URL}/http/fcon/write/sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
            "Fetch",
        ),
    ]
    assert {call.query.get("$top") for call in ctx.http.calls[1:]} == {"0"}


def test_the_write_sides_token_fetch_refused_fails_naming_it(context: MakeContext):
    ctx = context(
        _write_side(refusal(403, odata_error("No authorization for API_SALES_ORDER_SRV"), "sap")), name="write-side"
    )

    with pytest.raises(Fail) as failed:
        _check(ctx)

    assert failed.value.reason == (
        "SAP refused fetching the security token for the sales orders: No authorization for API_SALES_ORDER_SRV"
    )


def test_the_write_sides_token_fetch_answering_no_token_fails_naming_it(context: MakeContext):
    ctx = context(_write_side(answer_of(200, {"d": {"results": []}}, {"X-Fcon-Source": "sap"})), name="write-side")

    with pytest.raises(Fail, match="SAP gave no security token for fetching the security token for the sales orders"):
        _check(ctx)


def _with_metadata(product: str, prices: str):
    def answer(call: Call) -> WebAnswer:
        if call.url.endswith("/_info"):
            return info()
        given = product if call.path == PRODUCT_SERVICE else prices
        return answer_of(200, given, {"Content-Type": "application/xml", "X-Fcon-Source": "sap"})

    return answer


def test_an_api_whose_metadata_lacks_what_the_package_reads_fails_naming_it(context: MakeContext):
    prices = metadata(without(PRICE_READS, "A_SlsPrcgConditionRecord", "NumberOfDaysSinceLastChange"))
    ctx = context(_with_metadata(METADATA, prices), name="read-side")

    with pytest.raises(Fail) as failed:
        _check(ctx)

    assert failed.value.reason == (
        "SAP's API_SLSPRICINGCONDITIONRECORD_SRV lacks A_SlsPrcgConditionRecord.NumberOfDaysSinceLastChange, "
        "which this package reads"
    )


def test_every_name_an_apis_metadata_lacks_is_named(context: MakeContext):
    product = metadata(without(PRODUCT_READS, "A_Product", "to_ProductSalesTax", "ProductType"))
    ctx = context(_with_metadata(product, METADATA), name="read-side")

    with pytest.raises(Fail, match="lacks A_Product.ProductType, A_Product.to_ProductSalesTax, which this package"):
        _check(ctx)


def test_a_name_is_found_only_whole(context: MakeContext):
    fewer = without(PRODUCT_READS, "A_Product", "Product")
    product = metadata({**fewer, "A_Product": [*fewer["A_Product"], "ProductOldID"]})
    ctx = context(_with_metadata(product, METADATA), name="read-side")

    with pytest.raises(Fail, match="SAP's API_PRODUCT_SRV lacks A_Product.Product, which this package reads"):
        _check(ctx)


def test_a_field_another_entity_set_has_does_not_stand_for_the_one_read(context: MakeContext):
    fewer = without(PRODUCT_READS, "A_ProductSalesDelivery", "IsMarkedForDeletion")
    product = metadata({**fewer, "A_Product": [*fewer["A_Product"], "IsMarkedForDeletion"]})
    ctx = context(_with_metadata(product, METADATA), name="read-side")

    with pytest.raises(Fail, match="lacks A_ProductSalesDelivery.IsMarkedForDeletion, which this package reads"):
        _check(ctx)


def test_an_entity_set_the_metadata_lacks_is_named_alone(context: MakeContext):
    product = metadata({name: members for name, members in PRODUCT_READS.items() if name != "A_ProductSalesTax"})
    ctx = context(_with_metadata(product, METADATA), name="read-side")

    with pytest.raises(Fail, match="SAP's API_PRODUCT_SRV lacks A_ProductSalesTax, which this package reads"):
        _check(ctx)
