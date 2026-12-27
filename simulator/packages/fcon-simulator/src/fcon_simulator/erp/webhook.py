"""The webhook: each price added or changed pushed to the hub, in the background (design decision 7, A7; issue 124).

The hub's address is the setting FCON_SIMULATOR_ERP_1_WEBHOOK_URL, read once at start and
never from a call, the page or the control API (Threats); it must be a usable http or https address
(a host, a port from 1 to 65535 if it names one, no user name, password, space, control character or non-ASCII path),
else the simulator refuses to start. A change listener on prices hands each push to the system's
background thread, so a slow hub holds up nothing; each push is an event with the hub's answer.
A push is the event the hub's webhook receiver takes (#58): `{"id", "key", "time", "source",
"type"}`, naming the price by its business key, and signed `X-Fcon-Signature: sha256=<hex>` with
FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET when that is set (issue 124, design decision 6). A deleted
price, or a product, pushes nothing; there is no retry. A push goes to that address alone: it
follows no redirect and uses no proxy setting (Threats).
"""

import hashlib
import hmac
import http.client
import json
import re
import urllib.error
import urllib.request
import uuid
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from http import HTTPStatus
from urllib.parse import urlsplit

from fcon_simulator.erp.kinds import PRICES
from fcon_simulator.kit import Change, Event, SettingsError, SystemState

SETTING = "FCON_SIMULATOR_ERP_1_WEBHOOK_URL"
# The setting holding the key a push is signed with; the key is never shown or logged.
SECRET_SETTING = "FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET"  # noqa: S105  # the setting's name, not a secret
SIGNATURE_HEADER = "X-Fcon-Signature"
EVENT = "price.changed"
SOURCE = "erp-1"  # X-Fcon-Source on each push: the system that sends it
TIMEOUT_S = 5.0  # a push the hub has not answered by then failed (design.md, Threats)
NO_HUB = "not sent: no hub address"
TOO_MANY_WAITING = "not sent: too many waiting"
CANNOT_USE_ADDRESS = "failed: the address cannot be used"  # never the address: it may hold a secret
UNREADABLE_ANSWER = "failed: the hub's answer cannot be read"
HEADERS = {"Content-Type": "application/json", "X-Fcon-Source": SOURCE}
# A space or control character, which http.client refuses inside an address (CVE-2019-9740).
SPACE_OR_CONTROL = re.compile(r"[\x00-\x20\x7f]")

type Send = Callable[[str, bytes, Mapping[str, str]], str]


def hub_address(environ: Mapping[str, str]) -> str | None:
    """The hub's webhook address the setting gives, or None when unset.

    Refused (SettingsError), without echoing it, unless it is an http or https address a push can
    use (`_is_usable`).
    """
    address = environ.get(SETTING, "").strip()
    if not address:
        return None
    if not _is_usable(address):
        raise SettingsError(  # the address itself is not echoed: it may hold a secret
            f"{SETTING} is not a usable http or https address: it needs a host, a port from 1 to 65535 if it names"
            " one, and no user name, password, space, control character or non-ASCII path.",
            "Set it to the hub's webhook address, such as http://127.0.0.1:8080/webhooks/erp-1, or unset it.",
        )
    return address


def _is_usable(address: str) -> bool:
    """Whether `address` is an http or https address urllib can send to.

    That is: a host, a port from 1 to 65535 if it names one, no user name or password (urllib would
    read them as the host), no space or control character, and no non-ASCII character in its path
    or query (http.client would refuse those only at the first push; a non-ASCII host is sent in
    its ASCII form).
    """
    try:
        parts = urlsplit(address)
        port = parts.port  # read here, since urlsplit reads it only when asked: not a number, or above 65535, raises
    except ValueError:  # a host urlsplit cannot read (an unclosed "["), or such a port
        return False
    return (
        parts.scheme in {"http", "https"}
        and bool(parts.hostname)
        and port != 0  # None when it names no port
        and parts.username is None
        and not SPACE_OR_CONTROL.search(address)
        and (parts.path + parts.query).isascii()
    )


def webhook_secret(environ: Mapping[str, str]) -> bytes | None:
    """The key the setting gives pushes to be signed with, or None when it is unset (pushes go unsigned)."""
    secret = environ.get(SECRET_SETTING, "").strip()
    return secret.encode() if secret else None


def signed_headers(body: bytes, secret: bytes | None) -> dict[str, str]:
    """A push's headers: HEADERS, and with a secret its signature, the hex HMAC-SHA256 of the exact body."""
    if secret is None:
        return dict(HEADERS)
    return {**HEADERS, SIGNATURE_HEADER: "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: a 3xx is the hub's answer, recorded as it is."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """No new request for a redirect."""
        return


# Only to the address set: no redirect followed, no proxy from the environment.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def post_json(url: str, body: bytes, headers: Mapping[str, str]) -> str:
    """POST `body` to `url` once; the hub's status and phrase ("202 Accepted"), or "failed: <what went wrong>".

    What went wrong never quotes the address: a reason that would (http.client's, say, for a space
    inside it) is a fixed text instead, so the address reaches no event and no log line.
    """
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")  # noqa: S310 - http or https only, checked at start
    try:
        with OPENER.open(request, timeout=TIMEOUT_S) as answer:
            return _status(answer.status)
    except urllib.error.HTTPError as refused:
        with refused:  # its body is not read; closed so nothing is left open
            return _status(refused.code)
    except OSError as error:  # the hub not reached or not answering: the reason, which holds no path or query
        return f"failed: {error}"
    except ValueError, http.client.InvalidURL:  # their text quotes the address
        return CANNOT_USE_ADDRESS
    except http.client.HTTPException:  # an answer that is not HTTP; recorded, so it never reaches the log
        return UNREADABLE_ANSWER


def _status(code: int) -> str:
    """A status code with its phrase ("500 Internal Server Error"); a code with no phrase alone ("599")."""
    try:
        return f"{code} {HTTPStatus(code).phrase}"
    except ValueError:
        return str(code)


@dataclass(frozen=True)
class Webhook:
    """Where price changes go (None: nowhere), how they are sent, and the key they are signed with (None: unsigned)."""

    url: str | None
    send: Send = post_json
    secret: bytes | None = field(default=None, repr=False)
    _listened: weakref.WeakSet[SystemState] = field(default_factory=weakref.WeakSet[SystemState], compare=False)

    def listen(self, state: SystemState) -> None:
        """Push each price added or changed in `state` to the hub; once, however often it is asked."""
        if state in self._listened:
            return
        self._listened.add(state)
        state.change_listeners.append(partial(self._heard, state))

    def _heard(self, state: SystemState, change: Change) -> None:
        """Queue the push of a price added or changed; record at once one that cannot be sent."""
        if change.kind != PRICES.name or change.entry is None:
            return
        url = self.url
        body = json.dumps(_body(change, change.entry)).encode()
        if url is None:
            state.log_event(Event(change.at, EVENT, change.key, NO_HUB))
            return
        headers = signed_headers(body, self.secret)

        def push() -> None:
            state.log_event(Event(change.at, EVENT, change.key, self.send(url, body, headers)))

        if not state.in_background(push):
            state.log_event(Event(change.at, EVENT, change.key, TOO_MANY_WAITING))


def price_key(price: Mapping[str, object]) -> str:
    """A price's business key, as the SAP connector writes it (its design decision 3d).

    `<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`, then
    `|Customer=<customer>` for a customer's price (a number of all zeros is SAP's empty one); `%` written `%25` and `|` `%7C` in every part.
    """
    parts = ("Material", "SalesOrganization", "DistributionChannel", "ConditionType", "ConditionValidityStartDate")
    spelled = [_encoded(str(price[part])) for part in parts]
    customer = str(price.get("Customer", ""))
    return "|".join([*spelled, f"Customer={_encoded(customer)}"] if customer.strip("0") else spelled)


def _encoded(text: str) -> str:
    """A key's part with `%` written `%25` and `|` `%7C`."""
    return text.replace("%", "%25").replace("|", "%7C")


def _body(change: Change, price: Mapping[str, object]) -> dict[str, object]:
    """The push's JSON body for a price added or changed: the hub's event, a new id for each push."""
    return {
        "id": uuid.uuid4().hex,
        "key": price_key(price),
        "time": change.at.isoformat(),
        "source": SOURCE,
        "type": EVENT,
    }
