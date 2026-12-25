"""What the Users pages print: the users, the form that adds one, and a user with what may be changed (dashboard-pages).

Each view function takes what `fcon_server.users.managing` read and gives a frozen dataclass of
texts, addresses and forms, so the templates only print. A user is called by the name they sign in
with. Every form that changes one posts the version of the user its page read. A password typed is
never part of a view.
"""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from fcon_server.administration_forms import ADD_FIELD, YES
from fcon_server.run_views import (
    ADMINISTRATION_TABS,
    AFTER_FIELD,
    AUDIT_PATH,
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
from fcon_server.users.managing import DISABLED, ListedUser, UsersPage
from fcon_server.users.rights import RIGHTS, Action, Role
from fcon_server.users.rules import SHORTEST

ADMINISTRATION = Link("Administration", USERS_PATH)
USERS = Link("Users", USERS_PATH)
NEVER = "never"
TO_FIELD, RIGHT_FIELD, CHANGED_FIELD = "to", "right", "changed"
HOLDS, PERSONAL_DATA = "holds", "personal-data"  # the rights a person has besides their role, as a form names them
ADDED = "added"  # `?changed=added`: the user's page just after they were added


def user_path(name: str) -> str:
    """A user's page."""
    return f"{USERS_PATH}/{quote(name, safe='')}"


def _yes_no(given: bool) -> str:
    """Whether a person has a right, in a word."""
    return "yes" if given else "no"


def _seen(moment: datetime | None) -> str:
    """When a person was last seen, or that they never were."""
    return NEVER if moment is None else when(moment)


def _state_style(state: str) -> str:
    """The badge of a user's state."""
    return "" if state == DISABLED else "state-succeeded"


# -- the users ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class TypedUser:
    """What was typed in the form that adds a user, to put back when it is refused; never the password."""

    name: str = ""
    role: str = Role.VIEWER.value
    may_decide_holds: bool = False
    may_see_personal_data: bool = False


@dataclass(frozen=True)
class AddUserForm:
    """The form that adds a user, with what was typed; the password's rule beside its field."""

    typed: TypedUser
    roles: tuple[Choice, ...]
    password_hint: str = f"At least {SHORTEST} characters. It works for one sign-in; they then choose their own."
    action: str = USERS_PATH
    cancel_href: str = USERS_PATH


@dataclass(frozen=True)
class UserLine:
    """A user as the list shows them."""

    name: str
    display_name: str | None
    href: str
    role: str
    decides_holds: str
    sees_personal_data: str
    state: str
    state_style: str
    added: str
    last_seen: str


@dataclass(frozen=True)
class UsersView:
    """The Users page: a page of users by name, and the form that adds one when it is open."""

    shell: Shell
    lines: tuple[UserLine, ...]
    adding: AddUserForm | None
    add_href: str
    next: Link | None
    first: Link | None
    alert: str | None


def _roles(chosen: str) -> tuple[Choice, ...]:
    """The four roles, the chosen one marked."""
    return tuple(Choice(role.value, role.value, role.value == chosen) for role in Role)


def _user_line(user: ListedUser) -> UserLine:
    """A user's row."""
    return UserLine(
        user.name,
        user.display_name,
        user_path(user.name),
        user.role.value,
        _yes_no(user.may_decide_holds),
        _yes_no(user.may_see_personal_data),
        user.state,
        _state_style(user.state),
        when(user.added_at),
        _seen(user.last_seen_at),
    )


def users_view(who: Who, page: UsersPage, after: str, typed: TypedUser | None, alert: str | None = None) -> UsersView:
    """The page of users after the name `after`, the form open when `typed` is given, a refusal's text if any."""
    return UsersView(
        shell(
            who,
            current=USERS_PATH,
            heading="Users",
            path=USERS_PATH,
            crumbs=(ADMINISTRATION, USERS),
            fields=((AFTER_FIELD, after),),
            tabs=ADMINISTRATION_TABS,
        ),
        tuple(_user_line(user) for user in page.users),
        None if typed is None else AddUserForm(typed, _roles(typed.role)),
        address(USERS_PATH, ((ADD_FIELD, YES),)),
        None if page.next_after is None else Link("Next users", address(USERS_PATH, ((AFTER_FIELD, page.next_after),))),
        Link("First users", USERS_PATH) if after else None,
        alert,
    )


# -- a user ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RoleForm:
    """The form that gives a user another role."""

    action: str
    version: int
    roles: tuple[Choice, ...]


@dataclass(frozen=True)
class RightLine:
    """A right a person has besides their role: whether they have it, what it allows, and the form that gives or takes it."""

    text: str
    given: str
    allows: str
    form: ActionForm


@dataclass(frozen=True)
class UserView:
    """A user's page: what the list shows, who added them, and what may be changed."""

    shell: Shell
    state: str
    state_style: str
    role: str
    display_name: str | None
    added: str
    last_seen: str
    did: Link
    role_form: RoleForm
    rights: tuple[RightLine, ...]
    switch_heading: str
    switch_text: str
    switch: ActionForm
    password_action: str
    password_hint: str
    notice: str | None
    alert: str | None


def _right_line(user: ListedUser, right: str, says: tuple[str, str, str], *, is_given: bool) -> RightLine:
    """The row of a right, with Give for one the user has not and Take back for one they have.

    `says` is its name on the page, what it allows, and what the button gives, for a screen reader.
    """
    text, allows, about = says
    return RightLine(
        text,
        _yes_no(is_given),
        allows,
        ActionForm(
            f"{user_path(user.name)}/rights",
            "Take back" if is_given else "Give",
            version=user.row_version,
            about=about,
            fields=((RIGHT_FIELD, right), (TO_FIELD, _yes_no(not is_given))),
            is_quiet=True,
        ),
    )


def _rights(user: ListedUser) -> tuple[RightLine, ...]:
    """The two rights a person has besides their role."""
    lowest = RIGHTS[Action.DECIDE_HOLDS]
    waits = "" if user.role.rank >= lowest.rank else f" It counts once they are an {lowest} or above."
    return (
        _right_line(
            user,
            HOLDS,
            (
                "Approves held deliveries",
                f"Sees what waits for approval, and approves or refuses it.{waits}",
                "the right to approve held deliveries",
            ),
            is_given=user.may_decide_holds,
        ),
        _right_line(
            user,
            PERSONAL_DATA,
            (
                "Sees personal data",
                "Sees the values of what waits for approval and of what was sent; others see no value there.",
                "the right to see personal data",
            ),
            is_given=user.may_see_personal_data,
        ),
    )


def _notice(user: ListedUser, changed: str) -> str | None:
    """The line after a change of what the address names: how the user stands now."""
    article = "an" if user.role.value[0] in "aeiou" else "a"
    said = {
        ADDED: f"{user.name} is added, {article} {user.role}. Their password works for one sign-in.",
        "role": f"{user.name} is now {article} {user.role}, from their next page.",
        "rights": "The change holds from their next page.",
        "state": f"{user.name} is {user.state}.",
        "password": f"{user.name}'s new password works for one sign-in; then they choose their own."
        " They are signed out everywhere; their API tokens still work.",
    }
    return said.get(changed)


def user_view(who: Who, user: ListedUser, changed: str = "", alert: str | None = None) -> UserView:
    """The page of `user`, with the line of what was just `changed` or a refusal's text."""
    path, is_disabled = user_path(user.name), user.state == DISABLED
    return UserView(
        shell(
            who,
            current=USERS_PATH,
            heading=user.name,
            path=path,
            crumbs=(ADMINISTRATION, USERS, Link(user.name, path)),
        ),
        user.state,
        _state_style(user.state),
        user.role.value,
        user.display_name,
        f"{when(user.added_at)} by {user.added_by}",
        _seen(user.last_seen_at),
        Link("audit log", address(AUDIT_PATH, (("name", user.name),))),
        RoleForm(f"{path}/role", user.row_version, _roles(user.role.value)),
        _rights(user),
        "Enable" if is_disabled else "Disable",
        f"{user.name} can sign in again, with the password they had, and their tokens work again."
        if is_disabled
        else f"{user.name} is signed out at once and can no longer sign in, and every token of theirs stops working.",
        ActionForm(
            f"{path}/state",
            f"{'Enable' if is_disabled else 'Disable'} {user.name}",
            version=user.row_version,
            fields=((TO_FIELD, "active" if is_disabled else DISABLED),),
            is_quiet=True,
        ),
        f"{path}/password",
        f"At least {SHORTEST} characters. It works for one sign-in; they then choose their own. They are signed"
        " out everywhere at once; their API tokens keep working.",
        _notice(user, changed),
        alert,
    )
