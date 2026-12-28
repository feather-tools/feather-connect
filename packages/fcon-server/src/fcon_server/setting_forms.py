"""The forms that change an entry's setting, on the pages of a flow, a route and a dataset.

Each goes through the settings service (`fcon_server.catalog.operator_settings`), as `fcon settings`
does, which decides who may, takes the reason typed and audits each change and refusal. A change
that works is answered with a redirect (303); a refused one with a page and the refusal's text: 409
when someone else changed the value since it was read, a flow waits for another that is off, or a
dataset that declares no full comparison is given its schedule (saying what to do); 400
for a value or a reason; 403 for a role that may not; 404 for an entry the code does not declare.
"""

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server.catalog.known_settings import BadValueError, Kind, SettingRefusedError
from fcon_server.catalog.operator_settings import (
    DeclaresNoComparisonError,
    NeedsAReasonError,
    NoSuchEntryError,
    NotInCodeError,
    WaitsForAnOffFlowError,
    clear_setting,
    set_setting,
)
from fcon_server.pages import not_allowed_page
from fcon_server.run_pages import (
    CHANGED_SINCE_READ,
    as_sentence,
    caller_of,
    environment_of,
    store_of,
    with_reason,
)
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.users.rights import NotAllowedError

type Refused = Callable[[str, int], Response]
"""A page answering a refusal: its text, and the status."""


@dataclass(frozen=True)
class Pressed:
    """What a form sent: the setting's new value (None to clear the operator's), the version its page read, the reason."""

    value: str | None
    version: int
    reason: str


def refusal_text(refusal: NeedsAReasonError | SettingRefusedError) -> str:
    """Why a setting's value was not taken, as a sentence, and what would be for one that is no value of it."""
    text = as_sentence(refusal)
    return f"{text} {refusal.expected}" if isinstance(refusal, BadValueError) else text


def shown(work: Callable[[], Response]) -> Response:
    """The page `work` gives; 403 for a role that may not see it, 404 for an entry the code does not declare."""
    try:
        return work()
    except NotAllowedError:
        return not_allowed_page()
    except NotFoundError, NoSuchEntryError, NotInCodeError:
        raise HTTPException(404) from None


def answer_change(  # the change, what it is of, and the three pages that may answer it
    work: Callable[[], object], what: str, done: str, refused: Refused, reopened: Refused
) -> Response:
    """Runs one change of the entry's `what`; answers a redirect to `done`, or a page with the refusal's text.

    `refused(text, status)` is the page as it is now, `reopened` the one with the form open again,
    for a value or a reason to type once more.
    """

    def changed() -> Response:
        """The answer to the change, whatever came of it."""
        try:
            work()
        except ChangedBySomeoneElseError:
            return refused(CHANGED_SINCE_READ.format(what), 409)
        except WaitsForAnOffFlowError as refusal:
            return refused(as_sentence(refusal), 409)
        except DeclaresNoComparisonError as refusal:
            return refused(f"{as_sentence(refusal)} {refusal.fix}", 409)
        except (NeedsAReasonError, SettingRefusedError) as refusal:
            return reopened(refusal_text(refusal), 400)
        return RedirectResponse(done, status_code=303)

    return shown(changed)


def write_setting(request: Request, kind: Kind, name: str, setting: str, pressed: Pressed) -> None:
    """Sets or clears the setting of the `kind` named `name` as the caller, for the reason typed, at the version its page read."""
    store, caller = store_of(request), with_reason(caller_of(request), pressed.reason)
    protected = environment_of(request).protected
    if pressed.value is None:
        clear_setting(store, caller, name, setting, protected=protected, read_version=pressed.version, kind=kind)
    else:
        set_setting(
            store,
            caller,
            name,
            setting,
            pressed.value,
            protected=protected,
            read_version=pressed.version,
            kind=kind,
        )
