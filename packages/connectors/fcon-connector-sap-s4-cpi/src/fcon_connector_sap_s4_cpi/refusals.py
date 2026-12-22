"""Who refused a call, CPI or SAP, and the reason a refused read fails with (design decision 5).

The iFlow marks its own answers `X-Fcon-Source: cpi` and SAP's `X-Fcon-Source: sap`; an answer
without the mark is SAP's when it holds SAP's OData error object, else CPI's. CPI's marked 403 is
its allow-list; an unmarked 403 is CPI's role check, before the iFlow ran, which names the role
the client lacks; its other refusals give their status and text. SAP's give SAP's own message, from its
error object. Each text SAP or CPI gave is cut to 300 characters before it reaches a reason or a
log. A 401 never comes here (the kit raises `TokenRejected`), nor do 408, 425, 429 and 5xx (`Retry`).
"""

import json
from collections.abc import Mapping
from typing import Literal, cast

from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail

type Who = Literal["cpi", "sap"]

CUT = 300  # the longest text of SAP's or CPI's a reason holds
FORBIDDEN = 403  # CPI refusing the call: its allow-list (marked), or its role check (unmarked)


def _text(answer: WebAnswer) -> str:
    """The answer's body as text, cut to `CUT` characters."""
    return answer.body.decode("utf-8", errors="replace").strip()[:CUT]


def saps_message(answer: WebAnswer) -> str | None:
    """The message of SAP's OData error object in the answer (`{"error": {"message": {"value": ...}}}`); None without one."""
    try:
        spelled = cast(object, json.loads(answer.body))
    except ValueError:  # not JSON, or not UTF-8 text
        return None
    error = cast(Mapping[str, object], spelled).get("error") if isinstance(spelled, dict) else None
    message = cast(Mapping[str, object], error).get("message") if isinstance(error, dict) else None
    value = cast(Mapping[str, object], message).get("value") if isinstance(message, dict) else None
    return value if isinstance(value, str) else None


def who_answered(answer: WebAnswer) -> Who:
    """Who gave the answer: the iFlow's mark, else SAP when it holds SAP's error object, else CPI."""
    marked = answer.headers.get("x-fcon-source")
    if marked in ("cpi", "sap"):
        return marked
    return "sap" if saps_message(answer) is not None else "cpi"


def refused(answer: WebAnswer, what: str, entry_point: str) -> Fail:
    """The failure of a call CPI or SAP refused, saying who refused `what` ("reading the products") and why.

    `entry_point` ("read", "write") is the iFlow's entry point called, whose role a 403 may name.
    """
    if who_answered(answer) == "sap":
        message = saps_message(answer)
        return Fail(f"SAP refused {what}: {_text(answer) if message is None else message[:CUT]}")
    if answer.status == FORBIDDEN and answer.headers.get("x-fcon-source") != "cpi":
        return Fail(
            f"SAP Integration Suite refused {what}: the client may not call the iFlow's {entry_point} entry point, "
            f"give it the role fcon.{entry_point}"
        )
    if answer.status == FORBIDDEN:
        return Fail(f"SAP Integration Suite refused {what}, because its allow-list does not let the call through")
    return Fail(f"SAP Integration Suite refused {what}: {answer.status} {_text(answer)}")
