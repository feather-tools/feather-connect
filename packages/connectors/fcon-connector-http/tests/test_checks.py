"""Testing the connection: a side's address is asked, and any answer but a refused sign-in says it was reached.

Spec: http-connector, "Testing the connection asks the address". The kit's client raises for a
refused key, password or token itself (`fcon_sdk.boundary.web`).
"""

import pytest

from fcon_connector_http.checks import check_side
from fcon_sdk.boundary.web import RedirectedElsewhere, WebAnswer
from fcon_sdk.changes import Fail, Retry

from .conftest import BASE_URL, Call, MakeContext, answer_of, busy


@pytest.mark.parametrize("status", [200, 302, 400, 404])
def test_any_answer_says_the_side_was_reached(context: MakeContext, status: int):
    ctx = context(lambda _: answer_of("<html>", status))

    check_side(ctx.ctx)

    assert [(call.method, call.url) for call in ctx.http.calls] == [("GET", BASE_URL)]


def test_a_redirect_elsewhere_says_the_side_was_reached(context: MakeContext):
    def answer(_: Call) -> WebAnswer:
        raise RedirectedElsewhere(
            "a signed-in call may go only to the side's base address, not https://www.example.test"
        )

    check_side(context(answer).ctx)


def test_a_sign_in_with_no_right_to_the_address_fails_the_side(context: MakeContext):
    with pytest.raises(Fail, match=r"^the address answered 403: it refuses the side's sign-in$"):
        check_side(context(lambda _: answer_of("", 403)).ctx)


@pytest.mark.parametrize("status", [429, 503])
def test_an_answer_that_may_pass_says_the_side_was_reached(context: MakeContext, status: int):
    def answer(call: Call) -> WebAnswer:
        raise busy(call, status)

    check_side(context(answer).ctx)


@pytest.mark.parametrize(
    ("err", "reason"),
    [
        (
            Retry(reason="GET shop.example.test could not be reached: refused"),
            "GET shop.example.test could not be reached: refused",
        ),
        (ConnectionResetError("reset"), "GET got no answer: ConnectionResetError"),
    ],
    ids=["not-reached", "cut-off"],
)
def test_no_answer_fails_the_side_saying_why(context: MakeContext, err: Exception, reason: str):
    def answer(_: Call) -> WebAnswer:
        raise err

    with pytest.raises(Fail) as failed:
        check_side(context(answer).ctx)

    assert failed.value.reason == reason


def test_an_address_that_wants_a_sign_in_the_side_does_not_have_fails_it(context: MakeContext):
    with pytest.raises(Fail, match=r"^the address wants a sign-in, and the side is set to none$"):
        check_side(context(lambda _: answer_of("", 401)).ctx)
