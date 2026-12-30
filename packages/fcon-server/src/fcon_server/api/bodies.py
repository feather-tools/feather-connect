"""What every API route shares (server-commands, design decisions 2 and 5): the store, the caller and its right, and a body's row version and reason.

`Calling` puts the token's caller on a route; `allowed` refuses a caller below an action's role
before the body is read; `row_version` and `with_reason` read the two fields every change sends.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, cast

from fastapi import Depends
from starlette.requests import Request

from fcon_server.api.access import api_caller, json_body
from fcon_server.api.environment import LONGEST_REASON, is_plain_text
from fcon_server.api.errors import bad_request
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require

type Calling = Annotated[Caller, Depends(api_caller)]
type Body = Annotated[dict[str, object], Depends(json_body)]


def store_of(request: Request) -> Store:
    """The app's store."""
    return cast(Store, request.app.state.store)


def allowed(action: Action) -> Callable[[Request, Caller], None]:
    """A dependency refusing a caller whose role is below `action`'s, put before the body's.

    So a caller without the right gets 403 whatever it sends, before its body is read; the
    service checks again, as it does for every caller.
    """

    def allowed_to(request: Request, caller: Calling) -> None:
        """Raises `NotAllowedError` (403, audited) when the caller may not take `action`."""
        require(store_of(request), caller, action)

    return allowed_to


def row_version(body: dict[str, object], of: str = "the task's row_version, as fcon runs gives it") -> int:
    """The body's `row_version`, a whole number; raises `ApiError` (422) for anything else, saying what to send."""
    found = body.get("row_version")
    if not isinstance(found, int) or isinstance(found, bool):
        raise bad_request("row_version is not a whole number", f"Send {of}.")
    return found


def with_reason(caller: Caller, body: dict[str, object]) -> Caller:
    """The caller with the body's `reason` in its context, for the change's audit record.

    Raises `ApiError` (422) for a reason that is not text, holds a control character, or is longer
    than `LONGEST_REASON`.
    """
    reason = body.get("reason")
    if reason is not None and not is_plain_text(reason, LONGEST_REASON):
        raise bad_request(
            f"reason is not a text of at most {LONGEST_REASON} characters, with no control character",
            "Say why in a sentence, on one line.",
        )
    return replace(caller, context=replace(caller.context, reason=reason))
