"""What a connection's page prints of how each side signs in, when its operator chooses it (spec: sign-in-choice; ADR 0057).

Each side has a card: a badge (Ready, Not chosen yet, Not ready, Failed), and what it signs in
with, its address and its values, a secret only as Set, with who set it and when; a side with
nothing chosen says what can't run until it is. `?sign_in=<side>` opens the side's form in its
card's place: every kind the package offers with its own fields, of which the stylesheet shows
the chosen kind's, so it needs no script. `sides_part` gives both; the template only prints them.
A refused Save opens the form again with what was typed (`Typed`), its secrets' fields empty, at the
versions first read, so a change by someone else since is still refused; one refused for such a
change opens at the versions now, its card beside it as it is.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from fcon_sdk.kit.sign_in import OAuth2
from fcon_sdk.kit.sign_in_choice import ApiKey, UserPassword, Way
from fcon_server.connections.shown_values import ShownSecret
from fcon_server.connections.sides_shown import ShownSide
from fcon_server.connections.sign_in_shown import sign_in_words
from fcon_server.connections.sign_in_values import listed
from fcon_server.run_views import address, when

SIGN_IN_FIELD, SAVED_FIELD = "sign_in", "saved"  # the page's query: the side whose form is open, the side just saved
VERSION_PREFIX = "version."  # a form's hidden field of the version the page read of a value: version.header
KIND_FIELD, ADDRESS_FIELD, REASON_FIELD = "kind", "base_url", "reason"

# Each way as an operator reads it: what it is called, and what it means. `_slug` names it for the stylesheet.
_WAYS = {
    "none": ("No sign-in", "The API is open to anyone who can reach it."),
    "api_key": ("API key", "One key, sent in a header with each call."),
    "password": ("User and password", "Sent with each call (HTTP Basic)."),
    "client_details": ("OAuth2, client details", "A client id and secret. The hub gets a token with them."),
    "refresh_token": ("OAuth2, refresh token", "For a system that gave you a refresh token once."),
}
_KEY_HINT = "Sent exactly as typed. If the API wants a word before the key, type that too."
_REFRESH_HINT = "One refresh token serves one side only."
_FOR_ANOTHER_ADDRESS = "Set for another address"
_ARE_SENT = "Client details are sent"
_CLIENT_AUTHS = {"basic": "In a header (usual)", "body": "In the form"}


def _slug(way: Way) -> str:
    """The way's name here and in the stylesheet; an OAuth2 one by its grant."""
    if isinstance(way, OAuth2):
        return "client_details" if way.grant == "client_credentials" else "refresh_token"
    return way.way


def _needs_refresh_token(way: OAuth2) -> bool:
    """Whether the way signs in with a refresh token, whose field the kit makes sure it names."""
    return way.grant == "refresh_token"


def way_label(way: Way) -> str:
    """A way as an operator reads it: "API key"."""
    return _WAYS[_slug(way)][0]


@dataclass(frozen=True)
class Typed:
    """What a refused Save had typed: the kind, and the form's values by their fields' names.

    Secrets may be among them: they are never printed, and a secret's field always opens empty.
    """

    option: str
    values: Mapping[str, str] = field(repr=False)


# -- a side's card ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class CardRow:
    """A line of a side's card: what, and its value; or a badge with a detail, for a secret and a value not set."""

    label: str
    value: str = ""
    badge: str = ""
    is_set: bool = True
    detail: str = ""
    is_problem: bool = False


@dataclass(frozen=True)
class SideCard:
    """A side as its card shows it: its badge and that badge's style, its lines, or what waits for a choice."""

    side: str
    title: str
    badge: str
    style: str
    action: str
    href: str
    rows: tuple[CardRow, ...]
    waiting: str


def _set_by(secret: ShownSecret) -> str:
    """Who set a secret last, and when."""
    return "" if secret.changed_at is None else f"{secret.changed_by}, {when(secret.changed_at)}"


def _is_for_another_address(shown: ShownSide, name: str) -> bool:
    """Whether the side's secret field `name` is set, but for another address than it would go to."""
    return any(each.name == name and each.is_for_another_address for each in shown.unmet)


def _row(shown: ShownSide, label: str, name: str) -> CardRow:
    """The card's line of the connection's field `name`."""
    if name in shown.secrets:
        secret = shown.secrets[name]
        if _is_for_another_address(shown, name):
            detail = "The address changed since, so it must be set again."
            return CardRow(label, badge=_FOR_ANOTHER_ADDRESS, is_set=False, detail=detail)
        return CardRow(label, badge="Set" if secret.is_set else "Not set", is_set=secret.is_set, detail=_set_by(secret))
    value = shown.values[name]
    return CardRow(label, value=value) if value else CardRow(label, badge="Not set", is_set=False)


def _rows(shown: ShownSide, way: Way) -> tuple[CardRow, ...]:
    """The lines of a side that signs in by `way`, as the approved mockup orders them."""
    rows = [CardRow("Signs in with", way_label(way)), _row(shown, "Address", shown.offered.choice.base_url)]
    if isinstance(way, ApiKey):
        rows += [_row(shown, "Header", way.header), _row(shown, "API key", way.key)]
    if isinstance(way, UserPassword):
        rows += [_row(shown, "User", way.user), _row(shown, "Password", way.password)]
    if isinstance(way, OAuth2):
        if shown.sign_in is not None:
            has_failed = shown.sign_in.state in ("failed", "paused")
            rows.append(CardRow("State", sign_in_words(shown.sign_in, when), is_problem=has_failed))
        rows += [_row(shown, "Token address", way.token_url), _row(shown, "Client id", way.client_id)]
        rows.append(_row(shown, "Client secret", way.client_secret))
        if _needs_refresh_token(way):
            rows.append(_row(shown, "Refresh token", str(way.refresh_token)))
        rows += _unusual(shown, way)
    return tuple(rows)


def _unusual(shown: ShownSide, way: OAuth2) -> list[CardRow]:
    """The lines of an OAuth2 side's scope and how its client details are sent, each only when not as the code gives it."""
    default, values = shown.offered.default, shown.values
    rows: list[CardRow] = []
    if way.scope is not None and (scope := values[way.scope]) and scope != default(way.scope):
        rows.append(CardRow("Scope", scope))
    if (name := way.client_auth_from) is not None and (sent := values[name]) and sent != default(name):
        rows.append(CardRow(_ARE_SENT, _CLIENT_AUTHS[sent]))
    return rows


def _waiting(shown: ShownSide) -> str:
    """What can't run while the side has no sign-in chosen."""
    if not shown.users:
        return f"Nothing {'reads' if shown.side == 'read' else 'delivers'} through this side yet."
    what = "can’t be read" if shown.side == "read" else "can’t deliver"
    return f"{listed(tuple(dict.fromkeys(shown.users)))} {what} until you choose how this side signs in."


def _badge(shown: ShownSide) -> tuple[str, str]:
    """The card's badge and its style."""
    if shown.option is None:
        return "Not chosen yet", "waits"
    if shown.unmet:
        return "Not ready", "waits"
    if shown.sign_in is not None and shown.sign_in.state in ("failed", "paused"):
        return "Failed", "state-failed"
    return "Ready", "secret-set"


def _card(shown: ShownSide, path: str) -> SideCard:
    """The side's card on the connection's page at `path`."""
    badge, style = _badge(shown)
    way = None if shown.option is None else shown.offered.choice.kinds[shown.option]
    return SideCard(
        side=shown.side,
        title=f"{shown.side.capitalize()} side",
        badge=badge,
        style=style,
        action="Choose" if way is None else "Change",
        href=address(path, ((SIGN_IN_FIELD, shown.side),)),
        rows=() if way is None else _rows(shown, way),
        waiting=_waiting(shown) if way is None else "",
    )


# -- a side's form ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FormField:
    """One field of the form: its name and id, its label, the value it opens with (a secret's never), its hint, its options."""

    name: str
    label: str
    value: str = ""
    is_secret: bool = False
    hint: str = ""
    options: tuple[tuple[str, str], ...] = ()

    @property
    def id(self) -> str:
        """The field's id: its name, whose `.` a selector would read as a class, spelled with `-`."""
        return self.name.replace(".", "-")


@dataclass(frozen=True)
class KindFields:
    """One kind of the form: the value its radio posts, its style's name, its words, its fields in rows, what Save removes.

    `is_focused` is the one the page puts the focus on as it opens: the chosen one, else the first.
    """

    option: str
    slug: str
    label: str
    detail: str
    is_chosen: bool
    is_focused: bool
    rows: tuple[tuple[FormField, ...], ...]
    removes: str


@dataclass(frozen=True)
class SideForm:
    """A side's open form: where it posts, its kinds, the address, the versions the page read, the reason typed, Cancel."""

    side: str
    action: str
    kinds: tuple[KindFields, ...]
    address: FormField
    reason: FormField
    versions: tuple[tuple[str, int], ...]
    cancel_href: str
    alert: str | None


@dataclass(frozen=True)
class _Opening:
    """The form being opened: the side as it is, and what a refused Save had typed, if any.

    `is_changed` says that Save was refused for a change by someone else, which the page now shows.
    """

    shown: ShownSide
    typed: Typed | None
    is_changed: bool = False

    @property
    def chosen(self) -> str | None:
        """The kind the form opens on: the one typed, else the one in force."""
        return self.shown.option if self.typed is None else self.typed.option

    def field(self, option: str, name: str, label: str, hint: str = "") -> FormField:
        """The field of the kind `option` that holds the connection's field `name`: with what was typed, else its value in force."""
        offered = self.shown.offered
        posted = f"{option}.{offered.own_name(name)}"
        if offered.is_secret(name):
            secret = self.shown.secrets[name]
            if _is_for_another_address(self.shown, name) and self.shown.option == option:
                hint = "It was set for another address: type it again."
            elif secret.is_set and self.shown.option == option:
                hint = f"Set by {_set_by(secret)}. Leave empty to keep it; a new address needs it again."
            return FormField(posted, label, is_secret=True, hint=hint)
        return FormField(posted, label, self.value(posted, name), hint=hint)

    def value(self, posted: str, name: str) -> str:
        """What a plain field opens with."""
        in_force = self.shown.values[name] or ""
        return in_force if self.typed is None else self.typed.values.get(posted, in_force)

    def versions(self) -> tuple[tuple[str, int], ...]:
        """The version the form posts for each of the side's values: as first read, or as shown now."""
        shown = self.shown
        now = {
            f"{VERSION_PREFIX}{shown.offered.own_name(name)}": each.version
            for name, each in {**shown.settings, **shown.secrets}.items()
        }
        if self.typed is None or self.is_changed:
            return tuple(sorted(now.items()))
        return tuple((posted, int(self.typed.values.get(posted, "0"))) for posted in sorted(now))


def _fields(opening: _Opening, option: str, way: Way) -> tuple[tuple[FormField, ...], ...]:
    """The fields of the kind `option`, in rows, as the approved mockup lays them out."""
    if isinstance(way, ApiKey):
        header = opening.field(option, way.header, "Header")
        return (header,), (opening.field(option, way.key, "API key", _KEY_HINT),)
    if isinstance(way, UserPassword):
        return ((opening.field(option, way.user, "User"), opening.field(option, way.password, "Password")),)
    if isinstance(way, OAuth2):
        return _oauth2_fields(opening, option, way)
    return ()


def _oauth2_fields(opening: _Opening, option: str, way: OAuth2) -> tuple[tuple[FormField, ...], ...]:
    """The fields of an OAuth2 kind: its token address, client details, refresh token, scope, and how the details are sent."""
    has_refresh = _needs_refresh_token(way)
    goes = "the client details and the refresh token" if has_refresh else "the client details"
    rows = [
        (opening.field(option, way.token_url, "Token address", f"Where the hub gets a token. Only {goes} go there."),),
        (
            opening.field(option, way.client_id, "Client id"),
            opening.field(option, way.client_secret, "Client secret"),
        ),
    ]
    if has_refresh:
        rows.append((opening.field(option, str(way.refresh_token), "Refresh token", _REFRESH_HINT),))
    last: list[FormField] = []
    if way.scope is not None:
        last.append(opening.field(option, way.scope, "Scope (optional)"))
    if way.client_auth_from is not None:
        posted = f"{option}.{way.client_auth_from}"
        value = opening.value(posted, way.client_auth_from) or way.client_auth
        last.append(FormField(posted, _ARE_SENT, value, options=tuple(_CLIENT_AUTHS.items())))
    return (*rows, tuple(last)) if last else tuple(rows)


def _removes(shown: ShownSide, option: str) -> str:
    """What Save removes when `option` replaces the kind in force: the secrets kept for it; nothing for the same kind."""
    if shown.option is None or shown.option == option:
        return ""
    words = shown.offered.choice.needed(shown.option)
    kept = [each for name, each in words.items() if name in shown.secrets and shown.secrets[name].is_set]
    return f"Saving removes the {listed(kept)} kept for this side." if kept else ""


def _form(opening: _Opening, path: str, alert: str | None) -> SideForm:
    """The side's form on the connection's page at `path`, with a refused Save's text if any."""
    shown = opening.shown
    offered = shown.offered
    choice = offered.choice
    options = offered.options()
    focused = opening.chosen if opening.chosen in options else options[0]
    kinds = tuple(
        KindFields(
            option=option,
            slug=_slug(way),
            label=_WAYS[_slug(way)][0],
            detail=_WAYS[_slug(way)][1],
            is_chosen=opening.chosen == option,
            is_focused=focused == option,
            rows=_fields(opening, option, way),
            removes=_removes(shown, option),
        )
        for option, way in ((each, choice.kinds[each]) for each in options)
    )
    hint = "Calls go only here, and a redirect to another address stops the call."
    typed_reason = "" if opening.typed is None else opening.typed.values.get(REASON_FIELD, "")
    return SideForm(
        side=shown.side,
        action=sign_in_path(path, shown.side),
        kinds=kinds,
        address=FormField(
            ADDRESS_FIELD, "Address of the API", opening.value(ADDRESS_FIELD, choice.base_url), hint=hint
        ),
        reason=FormField(REASON_FIELD, "Reason", typed_reason, hint="Kept in the audit log with the change."),
        versions=opening.versions(),
        cancel_href=path,
        alert=alert,
    )


def sign_in_path(connection_path: str, side: str) -> str:
    """Where a side's form posts, on the connection whose page is at `connection_path`."""
    return f"{connection_path}/sign-in/{side}"


# -- the page's part -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SidesPart:
    """The Sign-in part of the page: the open form, if any, and the cards of the sides."""

    form: SideForm | None = None
    cards: tuple[SideCard, ...] = field(default=())


@dataclass(frozen=True)
class SideAsked:
    """What the page's Sign-in part was asked for: the side whose form is open, what a refused Save typed, and its text.

    `is_changed` says the side was changed by someone else since it was read: its card, as it is
    now, then stays beside the form.
    """

    side: str = ""
    typed: Typed | None = None
    alert: str | None = None
    is_changed: bool = False


def sides_part(sides: tuple[ShownSide, ...], path: str, asked: SideAsked) -> SidesPart:
    """The Sign-in part of the connection's page at `path`, opened as `asked`."""
    opened = next((each for each in sides if each.side == asked.side), None)
    form = None if opened is None else _form(_Opening(opened, asked.typed, asked.is_changed), path, asked.alert)
    shown = [each for each in sides if each is not opened or asked.is_changed]
    return SidesPart(form, tuple(_card(each, path) for each in shown))


def saved_notice(sides: tuple[ShownSide, ...], saved: str) -> str | None:
    """The one line after a Save, naming the side; only a side of the connection's own is repeated."""
    return f"Saved how the {saved} side signs in." if saved in {each.side for each in sides} else None


def changed_meanwhile(side: str) -> str:
    """What a Save says when someone else changed the side since its form was opened."""
    return (
        f"Someone else changed how the {side} side signs in since you opened it. "
        "It is shown as it is now: check it, then save again."
    )
