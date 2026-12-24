"""What the API tokens page prints: the tokens, the form that makes one, a new one once, and a revoke to confirm.

A token's text is in one view only, the answer to the form that made it (dashboard-pages, design
decision 14); every other shows what the database keeps, which never holds it.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from fcon_server.administration_forms import ADD_FIELD, YES
from fcon_server.run_views import (
    ADMINISTRATION_TABS,
    AFTER_FIELD,
    TOKENS_PATH,
    USERS_PATH,
    ActionForm,
    Choice,
    Link,
    Shell,
    Who,
    address,
    shell,
    when,
)
from fcon_server.user_views import ADMINISTRATION, NEVER, user_path
from fcon_server.users.rights import Role
from fcon_server.users.tokens import ACTIVE, DAYS, MOST_DAYS, ListedToken, MadeToken, TokensPage

TOKENS = Link("API tokens", TOKENS_PATH)
REVOKED_FIELD = "revoked"  # `?revoked=<name>`: the list just after a token was revoked
TOKEN_ROLES = (Role.VIEWER, Role.OPERATOR, Role.DEVELOPER)  # never the administrator's (server-commands, decision 1)


def token_path(name: str) -> str:
    """Where a token's revoke is confirmed, and where it posts."""
    return f"{TOKENS_PATH}/{name}/revoke"


@dataclass(frozen=True)
class TypedToken:
    """What was typed in the form that makes a token, to put back when it is refused."""

    name: str = ""
    user: str = ""
    role: str = Role.VIEWER.value
    days: str = str(DAYS)
    may_see_personal_data: bool = False
    may_decide_holds: bool = False
    may_only_publish: bool = False


@dataclass(frozen=True)
class MakeTokenForm:
    """The form that makes a token, with what was typed."""

    typed: TypedToken
    users: tuple[Choice, ...]
    roles: tuple[Choice, ...]
    most_days: int = MOST_DAYS
    action: str = TOKENS_PATH
    cancel_href: str = TOKENS_PATH


@dataclass(frozen=True)
class TokenLine:
    """A token as the list shows it: `owner` is the user it acts as, and `revoke` the page that confirms it for a live one."""

    name: str
    owner: Link
    role: str
    scope: str
    made: str
    last_used: str
    expires: str
    state: str
    state_style: str
    revoke_href: str | None


@dataclass(frozen=True)
class NewTokenShown:
    """A token just made: its name, itself, and until when it works."""

    name: str
    token: str
    until: str


@dataclass(frozen=True)
class TokensView:
    """The API tokens page: a page of tokens by name, the form when it is open, and the token just made."""

    shell: Shell
    lines: tuple[TokenLine, ...]
    made: NewTokenShown | None
    making: MakeTokenForm | None
    make_href: str
    next: Link | None
    first: Link | None
    notice: str | None
    alert: str | None
    empty: str = "No API token yet."


def _scope(token: ListedToken) -> str:
    """What the token may do within its role."""
    if token.may_only_publish:
        return "publish packages only"
    grants = ((token.may_see_personal_data, "personal data"), (token.may_decide_holds, "approvals"))
    return ", ".join(["all its role may", *(text for given, text in grants if given)])


def _token_line(token: ListedToken) -> TokenLine:
    """A token's row."""
    is_live = token.state == ACTIVE
    return TokenLine(
        token.name,
        Link("none", "") if token.user is None else Link(token.user, user_path(token.user)),
        token.role.value,
        _scope(token),
        when(token.made_at),
        NEVER if token.last_used_at is None else when(token.last_used_at),
        when(token.expires_at),
        token.state,
        "state-succeeded" if is_live else "",
        token_path(token.name) if is_live else None,
    )


def make_form(typed: TypedToken, users: Sequence[str]) -> MakeTokenForm:
    """The form to make a token for one of the active `users`, with what was typed."""
    return MakeTokenForm(
        typed,
        tuple(Choice(name, name, name == typed.user) for name in users),
        tuple(Choice(role.value, role.value, role.value == typed.role) for role in TOKEN_ROLES),
    )


@dataclass(frozen=True)
class TokensShown:
    """What the page shows besides the tokens: where it starts, the form, the token just made, one just revoked, a refusal."""

    after: str = ""
    making: MakeTokenForm | None = None
    made: MadeToken | None = None
    revoked: str | None = None
    alert: str | None = None


def tokens_view(who: Who, page: TokensPage, also: TokensShown) -> TokensView:
    """The page of tokens, with what it shows besides."""
    return TokensView(
        shell(
            who,
            current=USERS_PATH,
            heading="API tokens",
            path=TOKENS_PATH,
            crumbs=(ADMINISTRATION, TOKENS),
            fields=((AFTER_FIELD, also.after),),
            tabs=ADMINISTRATION_TABS,
        ),
        tuple(_token_line(token) for token in page.tokens),
        None if also.made is None else NewTokenShown(also.made.name, also.made.token, when(also.made.expires_at)),
        also.making,
        address(TOKENS_PATH, ((ADD_FIELD, YES),)),
        None
        if page.next_after is None
        else Link("Next tokens", address(TOKENS_PATH, ((AFTER_FIELD, page.next_after),))),
        Link("First tokens", TOKENS_PATH) if also.after else None,
        None if also.revoked is None else f"The token {also.revoked} is revoked: it no longer works.",
        also.alert,
    )


@dataclass(frozen=True)
class ConfirmView:
    """An act that can't be undone, to confirm: what stops working, the button, and the way back."""

    shell: Shell
    says: tuple[str, ...]
    form: ActionForm | None
    back: Link


def revoke_view(who: Who, token: ListedToken) -> ConfirmView:
    """The page that confirms a token's revoke, or says that it no longer works."""
    path = token_path(token.name)
    used = "It was never used." if token.last_used_at is None else f"It was last used at {when(token.last_used_at)}."
    says = (f"Whatever uses the token {token.name} stops working at once. This can't be undone.", used)
    is_live = token.state == ACTIVE
    return ConfirmView(
        shell(
            who,
            current=USERS_PATH,
            heading=f"Revoke {token.name}",
            path=path,
            crumbs=(ADMINISTRATION, TOKENS, Link(f"Revoke {token.name}", path)),
        ),
        says if is_live else (f"The token {token.name} is {token.state}: it no longer works.",),
        ActionForm(path, "Revoke") if is_live else None,
        Link("Back to the API tokens", TOKENS_PATH),
    )
