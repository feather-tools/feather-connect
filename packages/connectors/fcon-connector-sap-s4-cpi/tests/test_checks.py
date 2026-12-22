"""Testing an SAP connection: the iFlow's version and allow-list against the package's, then each API's metadata.

Spec: sap-s4-cpi-connector, "Testing the connection checks the iFlow"; design decision 8. The
package host runs the check once per set side, its logger named `fcon.flow.<side>-side`.
"""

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


def metadata(*names: str) -> str:
    """An API's `$metadata` naming `names`, as SAP's EDMX names an entity set, a property or a navigation."""
    return "<edmx:Edmx>" + "".join(f'<Property Name="{name}"/>' for name in names) + "</edmx:Edmx>"


METADATA = metadata(*PRODUCT_READS, *PRICE_READS)


def info(version: str = "1.0.0", allow_list: list[str] | None = None, entry_point: str = "read") -> WebAnswer:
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


@pytest.mark.parametrize("version", ["1.0.0", "1.0.1", "1.2.0"], ids=["the-same", "a-later-patch", "a-later-minor"])
def test_an_iflow_of_the_packages_major_version_and_no_older_passes(context: MakeContext, version: str):
    _check(context(_iflow(info(version)), name="read-side"))


@pytest.mark.parametrize("version", ["0.9.0", "2.0.0"], ids=["older", "a-later-major"])
def test_an_iflow_of_another_major_version_or_older_is_named(context: MakeContext, version: str):
    ctx = context(_iflow(info(version)), name="read-side")

    with pytest.raises(Fail) as failed:
        _check(ctx)

    assert failed.value.reason == (
        f"the iFlow is version {version} and the package needs 1.0.0: import the archive of this package version"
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


def test_the_write_side_reads_the_write_entry_points_account_only(context: MakeContext):
    ctx = context(_iflow(info(allow_list=[], entry_point="write")), name="write-side")

    _check(ctx)

    assert [call.url for call in ctx.http.calls] == [f"{BASE_URL}/http/fcon/write/_info"]


def _with_metadata(product: str, prices: str):
    def answer(call: Call) -> WebAnswer:
        if call.url.endswith("/_info"):
            return info()
        given = product if call.path == PRODUCT_SERVICE else prices
        return answer_of(200, given, {"Content-Type": "application/xml", "X-Fcon-Source": "sap"})

    return answer


def test_an_api_whose_metadata_lacks_what_the_package_reads_fails_naming_it(context: MakeContext):
    prices = metadata(*(name for name in PRICE_READS if name != "NumberOfDaysSinceLastChange"))
    ctx = context(_with_metadata(METADATA, prices), name="read-side")

    with pytest.raises(Fail) as failed:
        _check(ctx)

    assert failed.value.reason == (
        "SAP's API_SLSPRICINGCONDITIONRECORD_SRV lacks NumberOfDaysSinceLastChange, which this package reads"
    )


def test_every_name_an_apis_metadata_lacks_is_named(context: MakeContext):
    product = metadata(*(name for name in PRODUCT_READS if name not in ("to_ProductSalesTax", "ProductType")))
    ctx = context(_with_metadata(product, METADATA), name="read-side")

    with pytest.raises(Fail, match="SAP's API_PRODUCT_SRV lacks ProductType, to_ProductSalesTax, which this package"):
        _check(ctx)


def test_a_name_is_found_only_whole(context: MakeContext):
    product = metadata(*(name for name in PRODUCT_READS if name != "Product"), "ProductOldID")
    ctx = context(_with_metadata(product, METADATA), name="read-side")

    with pytest.raises(Fail, match="SAP's API_PRODUCT_SRV lacks Product, which this package reads"):
        _check(ctx)
