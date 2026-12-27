"""Feather Connect's connector for JSON web APIs: the package object a flow binds, and the words it describes an API with.

`package` is the one `ConnectorPackage` the `fcon.connectors` entry point names, shown as
"Connector for JSON web APIs" (issue #210; ADR 0057). Its connection is `HttpSettings`: each
side's address, and how it signs in, which the operator chooses. Its stream and its operation are
both named "records" and general: the flow gives the paths, the key and, with the names below, how
pages follow, how what changed is asked for, and how a repeat does no harm.

A stream with `one=` and no `changed=` is a `Full()` read: the hub asks the API for a record its
list no longer gives, and deletes it only on the API's "not found" (newest-version-wins, issue #206).
Any other is declared a read by change, `changed=` or not: the hub then never deletes a record only
because the list no longer gives it (design decision 4). Depends only on the
connector kit: never on the server, the command line, another connector or a flow (R13.16).
"""

from collections.abc import Mapping
from datetime import timedelta
from typing import cast

from fcon_connector_http.answers import Answer
from fcon_connector_http.calls import Request
from fcon_connector_http.changed import ChangedSince, Marked
from fcon_connector_http.checks import check_side
from fcon_connector_http.pages import CursorIn, NextLink, Offset, PageNumber
from fcon_connector_http.reading import RecordSource
from fcon_connector_http.repeats import Call, ExternalId, IdempotencyKey, SearchFirst, SetById
from fcon_connector_http.settings import HttpSettings
from fcon_connector_http.writing import RecordDestination
from fcon_sdk.change_detection import Cursor, Full
from fcon_sdk.kit import (
    ApiKey,
    Capabilities,
    ConnectorPackage,
    General,
    NoSignIn,
    OAuth2,
    Operation,
    SignInChoice,
    Stream,
    UserPassword,
)

READ_OPTIONS = ("path", "key", "records", "params", "pages", "changed", "overlap", "one", "deleted")
WRITE_OPTIONS = ("key", "repeat", "set", "create", "update", "delete", "created_id")
WHY_REPEAT = (
    "a call sent again after its answer was lost could write the record twice, such as create an order twice. "
    "SetById() with set=, or IdempotencyKey(), ExternalId(field) or SearchFirst(find), as the API allows, prevents it"
)
NO_CHANGE_FIELD = ""  # a list read whole each time has no field that says when a record changed


def _read_general(options: Mapping[str, object]) -> General:
    """A stream's key and how change is found: `Full()` for a whole list the hub can ask a record of, else by change."""
    changed = cast(ChangedSince | None, options.get("changed"))
    if changed is None and options.get("one") is not None:
        return General(str(options["key"]), Full())
    field = changed.field if isinstance(changed, ChangedSince) else NO_CHANGE_FIELD
    return General(str(options["key"]), Cursor(field, cast(timedelta | None, options.get("overlap"))))


def _write_general(options: Mapping[str, object]) -> General:
    """An operation's key, from the flow's options."""
    return General(str(options["key"]))


package = ConnectorPackage(
    name="fcon-connector-http",
    system="JSON web APIs",
    connection=HttpSettings,
    capabilities=Capabilities(read_modes=("cursor", "full", "events")),
    streams=(Stream("records", RecordSource, general=_read_general, needs=("path", "key"), overridable=READ_OPTIONS),),
    operations=(
        Operation(
            "records",
            RecordDestination,
            general=_write_general,
            needs=("key", "repeat"),
            why_needed={"repeat": WHY_REPEAT},
            overridable=WRITE_OPTIONS,
        ),
    ),
    check=check_side,
    sign_in=SignInChoice(
        kind="sign_in",
        base_url="base_url",
        kinds={
            "none": NoSignIn(),
            "api_key": ApiKey(header="header", key="api_key"),
            "password": UserPassword(user="user", password="password"),  # noqa: S106  # the fields' names, not values
            "client_details": OAuth2(
                grant="client_credentials",
                token_url="token_url",  # noqa: S106  # likewise
                client_id="client_id",
                client_secret="client_secret",  # noqa: S106  # likewise
                scope="scope",
                base_url="base_url",
                client_auth_from="client_auth",
            ),
            "refresh_token": OAuth2(
                grant="refresh_token",
                token_url="token_url",  # noqa: S106  # likewise
                client_id="client_id",
                client_secret="client_secret",  # noqa: S106  # likewise
                refresh_token="refresh_token",  # noqa: S106  # likewise
                scope="scope",
                base_url="base_url",
                client_auth_from="client_auth",
            ),
        },
    ),
)

__all__ = [
    "Answer",
    "Call",
    "ChangedSince",
    "CursorIn",
    "ExternalId",
    "HttpSettings",
    "IdempotencyKey",
    "Marked",
    "NextLink",
    "Offset",
    "PageNumber",
    "Request",
    "SearchFirst",
    "SetById",
    "package",
]
