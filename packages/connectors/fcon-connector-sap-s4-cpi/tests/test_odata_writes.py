"""The OData client's write half: a POST through the write entry point with SAP's security token and session.

The token is fetched once for the client (one block of one operation) with a GET of the entity set,
`$top=0` and `X-CSRF-Token: Fetch`; it and the session cookies go with each post. A token SAP
refuses (403, `X-CSRF-Token: Required`) is fetched again once and the post sent again; refused
twice, the block fails. Spec: sap-s4-cpi-connector, "A refused security token is fetched again",
"A security token refused twice stops the posting", "Postings go only through the write entry
point"; design decisions 2 and 6.
"""

from collections.abc import Callable
from datetime import timedelta

import pytest

from fcon_connector_sap_s4_cpi.odata import ODataClient
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail, Retry

from .conftest import WRITE_ENTRY, Call, FakeContext, MakeContext, answer_of, refusal

ORDERS = "sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder"
POSTING = "posting the sales orders"
TOKEN = "t0k3n-1"
COOKIES = "SAP_SESSIONID_ERP1_100=s3ss10n; path=/; HttpOnly\nsap-usercontext=sap-client=100; path=/"
ORDER = {"SalesOrderType": "OR", "PurchaseOrderByCustomer": "INV-000001", "to_Item": [{"Material": "FG-1001"}]}


def fetched(token: str = TOKEN, cookies: str | None = COOKIES) -> WebAnswer:
    """SAP's answer to a token fetch: an empty list, the token, and the session's cookies as the kit joins them."""
    headers = {"X-Fcon-Source": "sap", "X-CSRF-Token": token}
    if cookies is not None:
        headers["Set-Cookie"] = cookies
    return answer_of(200, {"d": {"results": []}}, headers)


def posted(number: str = "1000000001") -> WebAnswer:
    return answer_of(201, {"d": {"SalesOrder": number}}, {"X-Fcon-Source": "sap"})


TOKEN_REFUSED = answer_of(403, {"error": {"message": {"value": "CSRF token validation failed"}}}, {
    "X-Fcon-Source": "sap",
    "X-CSRF-Token": "Required",
})  # fmt: skip


def sap(*posts: WebAnswer) -> Callable[[Call], WebAnswer]:
    """SAP answering each token fetch with a new token, and the posts in turn with `posts` (else 201)."""
    left = list(posts)
    fetches = iter(range(1, 100))

    def answer(call: Call) -> WebAnswer:
        if call.method == "GET":
            return fetched(f"t0k3n-{next(fetches)}")
        return left.pop(0) if left else posted()

    return answer


def client(ctx: FakeContext) -> ODataClient:
    return ODataClient(ctx, POSTING, "write")


def test_a_post_fetches_the_token_first_through_the_write_entry_point(context: MakeContext):
    ctx = context(sap(), name="shop-sales")

    client(ctx).post(ORDERS, ORDER)

    fetch = ctx.http.calls[0]
    assert (fetch.method, fetch.url.split("?")[0], fetch.query) == ("GET", WRITE_ENTRY + ORDERS, {"$top": "0"})
    assert fetch.headers["X-CSRF-Token"] == "Fetch"


def test_a_post_sends_the_record_as_json_through_the_write_entry_point(context: MakeContext):
    ctx = context(sap())

    client(ctx).post(ORDERS, ORDER)

    sent = ctx.http.calls[1]
    assert (sent.method, sent.url, sent.json) == ("POST", WRITE_ENTRY + ORDERS, ORDER)
    assert (sent.headers["Content-Type"], sent.headers["Accept"]) == ("application/json", "application/json")


def test_a_post_sends_the_token_and_the_sessions_cookies_without_their_attributes(context: MakeContext):
    ctx = context(lambda call: fetched() if call.method == "GET" else posted())

    client(ctx).post(ORDERS, ORDER)

    sent = ctx.http.calls[1].headers
    assert (sent["X-CSRF-Token"], sent["Cookie"]) == (
        TOKEN,
        "SAP_SESSIONID_ERP1_100=s3ss10n; sap-usercontext=sap-client=100",
    )


def test_a_token_without_a_session_is_sent_without_cookies(context: MakeContext):
    ctx = context(lambda call: fetched(cookies=None) if call.method == "GET" else posted())

    client(ctx).post(ORDERS, ORDER)

    assert "Cookie" not in ctx.http.calls[1].headers


def test_the_token_is_fetched_once_for_the_clients_posts(context: MakeContext):
    ctx = context(sap())
    posting = client(ctx)

    posting.post(ORDERS, ORDER)
    posting.post(ORDERS, ORDER)

    assert [call.method for call in ctx.http.calls] == ["GET", "POST", "POST"]
    assert len({call.headers["X-Correlation-Id"] for call in ctx.http.calls}) == 1


def test_a_post_gives_saps_answer_for_the_caller_to_judge(context: MakeContext):
    refused = refusal(400, {"error": {"message": {"value": "The material FG-9999 does not exist."}}}, "sap")
    ctx = context(sap(refused))

    assert client(ctx).post(ORDERS, ORDER) is refused


def test_a_refused_token_is_fetched_again_and_the_post_sent_again_with_it(context: MakeContext):
    ctx = context(sap(TOKEN_REFUSED))

    answer = client(ctx).post(ORDERS, ORDER)

    assert answer.status == 201
    assert [(call.method, call.headers["X-CSRF-Token"]) for call in ctx.http.calls] == [
        ("GET", "Fetch"),
        ("POST", "t0k3n-1"),
        ("GET", "Fetch"),
        ("POST", "t0k3n-2"),
    ]


def test_a_token_refused_twice_fails_the_block_without_a_third_fetch(context: MakeContext):
    ctx = context(sap(TOKEN_REFUSED, TOKEN_REFUSED))

    with pytest.raises(Fail) as failed:
        client(ctx).post(ORDERS, ORDER)

    assert failed.value.reason == "SAP refused the security token for posting the sales orders, after fetching it again"
    assert [call.method for call in ctx.http.calls] == ["GET", "POST", "GET", "POST"]


def test_a_403_without_the_token_required_is_not_a_refused_token(context: MakeContext):
    refused = refusal(403, {"error": {"message": {"value": "No authorization"}}}, "sap")
    ctx = context(sap(refused))

    assert client(ctx).post(ORDERS, ORDER) is refused
    assert len(ctx.http.calls) == 2


def test_a_refused_token_fetch_fails_saying_who_refused_it(context: MakeContext):
    ctx = context(lambda _: refusal(403, "Forbidden", "cpi"))

    with pytest.raises(Fail) as failed:
        client(ctx).post(ORDERS, ORDER)

    assert failed.value.reason == (
        "SAP Integration Suite refused posting the sales orders, because its allow-list does not let the call through"
    )


def test_a_fetch_answering_no_token_fails(context: MakeContext):
    ctx = context(lambda _: answer_of(200, {"d": {"results": []}}, {"X-Fcon-Source": "sap"}))

    with pytest.raises(Fail) as failed:
        client(ctx).post(ORDERS, ORDER)

    assert failed.value.reason == "SAP gave no security token for posting the sales orders"


def test_a_post_off_the_allow_list_fails_before_anything_is_sent(context: MakeContext):
    ctx = context(sap())

    with pytest.raises(
        Fail, match="the package's allow-list does not let POST sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
    ):
        client(ctx).post("sap/opu/odata/sap/API_PRODUCT_SRV/A_Product", ORDER)

    assert ctx.http.calls == []


def test_the_token_fetch_alone_answers_the_token(context: MakeContext):
    ctx = context(sap())

    client(ctx).fetch_token(ORDERS)

    assert [(call.method, call.headers["X-CSRF-Token"]) for call in ctx.http.calls] == [("GET", "Fetch")]


@pytest.mark.parametrize(("asked", "waited"), [(None, 15), (timedelta(minutes=1), 15), (timedelta(minutes=20), 20)])
def test_a_post_with_no_answer_is_retried_after_sap_has_finished_with_it(
    context: MakeContext, asked: timedelta | None, waited: int
):
    def unanswered(call: Call) -> WebAnswer:
        if call.method == "GET":
            return fetched()
        raise Retry(asked, "POST cpi answered 504")

    with pytest.raises(Retry) as raised:
        client(context(unanswered)).post(ORDERS, ORDER)

    assert (raised.value.after, raised.value.reason) == (timedelta(minutes=waited), "POST cpi answered 504")
