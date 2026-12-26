"""What an answer's status means: done, not there, refused for one record, or refused for every one.

`is_not_there` is the only way anything here is taken for gone, so it is strict: a "not found" of
another address, or one that is not the API's own (a proxy's page), fails instead. `refused_write`
tells a refusal of one record, which is set aside (`SetAside`), from one of the call itself, which
fails the block. Pure rules: nothing here calls the API, and no key or record reaches a reason.
"""

from fcon_connector_http.answers import api_message, is_json_or_empty
from fcon_sdk.boundary.signing_in import SignInFail
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail

UNAUTHORIZED = 401  # reaches a connector only from a side with no sign-in: the kit raises for the others
CONFLICT = 409  # the API has such a record already, or still works on an earlier try
NOT_FOUND = (404, 410)  # the answers that say something is not there: "not found" and "gone"
# Answers about the call itself, not the record it carries: no sign-in, no right to it, no such method or kind of body.
_ABOUT_THE_CALL = frozenset({UNAUTHORIZED, 402, 403, 405, 406, 407, 415})


class SetAside(Exception):
    """One record can't be written, for its own `reason`: the hub sets it aside, and the others go on."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_success(answer: WebAnswer) -> bool:
    """Whether the API did what it was asked."""
    return 200 <= answer.status < 300  # the success statuses


def is_not_there(answer: WebAnswer, what: str) -> bool:
    """Whether the API says that what the called address names is not there.

    Raises `Fail`, naming `what` was called, for a "not found" that says nothing of it: one of
    another address it was redirected to, or one that is not JSON, which a proxy gives for a path
    the API may not even have.
    """
    if answer.status not in NOT_FOUND:
        return False
    if answer.is_redirected:
        raise refused_call(answer, f"{what} was redirected to an address that")
    if not is_json_or_empty(answer):
        raise Fail(f"{what} answered {answer.status} with something other than JSON: check that the API has that path")
    return True


def refused_call(answer: WebAnswer, what: str) -> Fail:
    """The failure of a call the API refused, for `raise`: `what` was called, the status and the API's own message.

    An API that wants a sign-in, of a side that has none, fails the whole task, not one batch of keys.
    """
    kind = SignInFail if answer.status == UNAUTHORIZED else Fail
    return kind(f"{what} answered {_said(answer)}")


def refused_write(answer: WebAnswer, what: str, *, names_the_record: bool) -> SetAside | Fail:
    """What a refused call for one record is, for `raise`: that record's own refusal, or one every record would get.

    A "not found" is the record's own only where the path called names it (`names_the_record`).
    """
    is_the_records = 400 <= answer.status < 500 and answer.status not in _ABOUT_THE_CALL
    if not is_the_records or (answer.status in NOT_FOUND and not names_the_record):
        return refused_call(answer, what)
    return SetAside(f"the API answered {_said(answer)}")


def _said(answer: WebAnswer) -> str:
    """An answer's status, with the API's own message when it gives one."""
    message = api_message(answer)
    return f"{answer.status}{'' if message is None else f': {message}'}"
