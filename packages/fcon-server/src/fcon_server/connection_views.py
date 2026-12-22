"""What the Connections pages print: the list, and a connection's values with their forms (connection-pages).

Each view function takes what `fcon_server.connections.viewing` read and gives a frozen dataclass
of texts, addresses and form fields, so the templates only print. A setting's source reads `code`,
`operator: <who>, <when>` or `not set`; a secret shows only as Set or Not set, with who changed
it and when (design decision 4). A form opens in its row by address, `?edit=<setting>` or
`?secret=<name>`, and posts the version the page read (decisions 1 and 2). No view holds a
secret's value: the secret's form has no value to put back. The page's last test and its Test
connection, or "Testing…" while a test asked for is not done (run-actions, design decision 4);
under it, a connector package's self-check's lines in words, as `fcon connections show` says them
(connector-packages, design decision 5). For a connection that signs in with OAuth2, one Sign-in
line per set side, in the words `fcon connections show` uses, as text a screen reader reads
(issue 88, UI checklist).
"""

from dataclasses import dataclass
from urllib.parse import quote

from fcon_server.connections.self_check import line_text
from fcon_server.connections.sign_in_shown import ShownSignIn, sign_in_words
from fcon_server.connections.viewing import LastTest, ShownConnection, ShownSecret, ShownSetting, Source
from fcon_server.run_views import CONNECTIONS_PATH, Link, Shell, Who, address, shell, when

# Query fields of a connection's page: the setting or secret whose form is open, and the value just changed.
EDIT_FIELD, SECRET_FIELD, CHANGED_FIELD = "edit", "secret", "changed"
# What a setting's form posts in its field `change`, beside the reason and the version: set the value typed, or clear it.
SET_CHANGE, CLEAR_CHANGE = "set", "clear"
NOT_IN_CODE = "no longer in the code"
COUNT = "{} of {} set"
NO_TEST_YET = "No test yet"


def connection_path(name: str) -> str:
    """A connection's page."""
    return f"{CONNECTIONS_PATH}/{quote(name, safe='')}"


def setting_path(connection: str, setting: str) -> str:
    """Where a setting's forms post."""
    return f"{connection_path(connection)}/settings/{quote(setting, safe='')}"


def test_path(connection: str) -> str:
    """Where a connection's Test connection posts."""
    return f"{connection_path(connection)}/test"


def secret_path(connection: str, secret: str) -> str:
    """Where a secret's form posts."""
    return f"{connection_path(connection)}/secrets/{quote(secret, safe='')}"


def _used_by(connection: ShownConnection) -> str:
    """What uses the connection, or that the code no longer names it."""
    return ", ".join(connection.users) if connection.is_in_code else NOT_IN_CODE


# -- the list ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ListLine:
    """A connection as the list shows it."""

    name: str
    href: str
    used_by: str
    settings: str
    secrets: str
    last_test: str


@dataclass(frozen=True)
class ListView:
    """The Connections page: one line per connection."""

    shell: Shell
    lines: tuple[ListLine, ...]
    empty: str = "No connection yet. Connections appear here once recorded code names one."


def last_test_text(test: LastTest | None) -> str:
    """A connection's last test: `No test yet`, `OK <when>` or `Failed <when>: <reason>`."""
    if test is None:
        return NO_TEST_YET
    if test.is_ok:
        return f"OK {when(test.tested_at)}"
    return f"Failed {when(test.tested_at)}: {test.reason}"


def list_view(who: Who, connections: list[ShownConnection]) -> ListView:
    """The Connections page for `who`."""
    lines = tuple(
        ListLine(
            name=each.name,
            href=connection_path(each.name),
            used_by=_used_by(each),
            settings=COUNT.format(each.settings_set, len(each.settings)),
            secrets=COUNT.format(each.secrets_set, len(each.secrets)),
            last_test=last_test_text(each.last_test),
        )
        for each in connections
    )
    return ListView(
        shell=shell(who, current=CONNECTIONS_PATH, heading="Connections", path=CONNECTIONS_PATH), lines=lines
    )


# -- a connection ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    """What a connection's page was asked for: the form open, the value just changed.

    When a refused form is opened again, `typed` is the setting's value that was typed and
    `version` the version first read; otherwise the form takes the value and version in force.
    """

    edit: str = ""
    secret: str = ""
    changed: str = ""
    typed: str | None = None
    version: int | None = None


@dataclass(frozen=True)
class EditForm:
    """A setting's open Edit: where it posts, the version it read, the value in its field, and Cancel."""

    action: str
    version: int
    value: str
    cancel_href: str


@dataclass(frozen=True)
class ClearForm:
    """A setting's Clear, only while the operator's value is in force over a code default: where it posts, the version it read."""

    action: str
    version: int
    reason_id: str


@dataclass(frozen=True)
class SettingLine:
    """A setting as its connection's page shows it, with its Edit link and its forms."""

    setting: str
    value: str
    source: str
    edit_href: str
    editing: EditForm | None
    clear: ClearForm | None


@dataclass(frozen=True)
class SecretForm:
    """A secret's open Set or Replace: where it posts, the version it read, and Cancel. It never holds a value."""

    action: str
    version: int
    cancel_href: str


@dataclass(frozen=True)
class SecretLine:
    """A secret as its connection's page shows it: Set or Not set (and its badge's style), who changed it and when, its link and form."""

    secret: str
    state: str
    badge: str
    changed: str
    open: Link
    editing: SecretForm | None


@dataclass(frozen=True)
class SignInLine:
    """A side's Sign-in line: the side, as the page names it ("Read side"), and where its sign-in stands, in words."""

    side: str
    label: str
    text: str


@dataclass(frozen=True)
class ConnectionView:
    """A connection's page: what uses it, its settings and secrets, the notice or refusal of the last change, its last test.

    `test_lines` are the last test's self-check's lines in words, one per side, stream, operation
    and warning; none for a test that was no self-check. `test_action` is where Test connection
    posts, None for a connection the code no longer names; `is_testing` says a test asked for is
    not done, so the page shows "Testing…" and refreshes itself. `sign_ins` are the Sign-in lines
    of a connection that signs in with OAuth2, one per set side; none for any other.
    """

    shell: Shell
    used_by: str
    settings: tuple[SettingLine, ...]
    secrets: tuple[SecretLine, ...]
    notice: str | None
    alert: str | None
    last_test: str
    test_lines: tuple[str, ...]
    test_action: str | None
    is_testing: bool
    sign_ins: tuple[SignInLine, ...] = ()


def source_text(setting: ShownSetting) -> str:
    """Where a setting's value in force comes from: `code`, `operator: <who>, <when>` or `not set`."""
    if setting.source is Source.OPERATOR and setting.changed_at is not None:
        return f"operator: {setting.changed_by}, {when(setting.changed_at)}"
    return str(setting.source)


def _setting_line(name: str, setting: ShownSetting, asked: Asked) -> SettingLine:
    """A setting's row; its Edit form is open when asked for, its Clear form while an operator's value is in force."""
    action = setting_path(name, setting.setting)
    value = setting.value or ""
    editing = None
    if asked.edit == setting.setting:
        version = setting.version if asked.version is None else asked.version
        typed = value if asked.typed is None else asked.typed
        editing = EditForm(action, version, typed, connection_path(name))
    clear = None
    if setting.source is Source.OPERATOR and setting.has_default:
        clear = ClearForm(action, setting.version, f"clear-reason-{setting.setting}")
    return SettingLine(
        setting=setting.setting,
        value=value,
        source=source_text(setting),
        edit_href=address(connection_path(name), ((EDIT_FIELD, setting.setting),)),
        editing=editing,
        clear=clear,
    )


def _secret_line(name: str, secret: ShownSecret, asked: Asked) -> SecretLine:
    """A secret's row; its form is open when asked for."""
    editing = None
    if asked.secret == secret.secret:
        version = secret.version if asked.version is None else asked.version
        editing = SecretForm(secret_path(name, secret.secret), version, connection_path(name))
    changed = f"{secret.changed_by}, {when(secret.changed_at)}" if secret.changed_at is not None else ""
    return SecretLine(
        secret=secret.secret,
        state="Set" if secret.is_set else "Not set",
        badge="secret-set" if secret.is_set else "secret-not-set",
        changed=changed,
        open=Link(
            "Replace" if secret.is_set else "Set", address(connection_path(name), ((SECRET_FIELD, secret.secret),))
        ),
        editing=editing,
    )


def _notice(connection: ShownConnection, changed: str) -> str | None:
    """The one line after a change, naming the value changed; only a name of the connection's own is repeated."""
    names = {each.setting for each in connection.settings} | {each.secret for each in connection.secrets}
    return f"Saved the change to {changed}." if changed in names else None


def _test_lines(test: LastTest | None) -> tuple[str, ...]:
    """The last test's self-check's lines in words; none without a test, or for a test that was no self-check."""
    return () if test is None else tuple(line_text(each) for each in test.lines)


def _sign_in_line(shown: ShownSignIn) -> SignInLine:
    """A side's Sign-in line, its time as the pages show times."""
    return SignInLine(shown.side, f"{shown.side.capitalize()} side", sign_in_words(shown, when))


def connection_view(who: Who, connection: ShownConnection, asked: Asked, refused: str | None = None) -> ConnectionView:
    """A connection's page for `who`, its forms opened as `asked`, with the text of a refused change if any."""
    name = connection.name
    path = connection_path(name)
    return ConnectionView(
        shell=shell(
            who,
            current=CONNECTIONS_PATH,
            heading=name,
            path=path,
            crumbs=(Link("Connections", CONNECTIONS_PATH), Link(name, path)),
        ),
        used_by=_used_by(connection),
        settings=tuple(_setting_line(name, each, asked) for each in connection.settings),
        secrets=tuple(_secret_line(name, each, asked) for each in connection.secrets),
        notice=_notice(connection, asked.changed),
        alert=refused,
        last_test=last_test_text(connection.last_test),
        test_lines=_test_lines(connection.last_test),
        test_action=test_path(name) if connection.is_in_code else None,
        is_testing=connection.is_testing,
        sign_ins=tuple(_sign_in_line(each) for each in connection.sign_ins),
    )
