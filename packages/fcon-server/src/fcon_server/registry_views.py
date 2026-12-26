"""What the Registry page prints: the package indexes in the order they are asked, and the registry's limits.

An index's password is never shown, only that one is set. A limit is typed in the unit it is read
in, as `fcon registry limits` takes it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fcon_server.administration_forms import ADD_FIELD, YES
from fcon_server.registry.administration import LimitsChange, ShownIndex, ShownRegistry
from fcon_server.registry.indexes import PYPI
from fcon_server.registry.limits import shown_bytes
from fcon_server.run_views import (
    ADMINISTRATION_TABS,
    REGISTRY_PATH,
    USERS_PATH,
    ActionForm,
    Link,
    Shell,
    Who,
    address,
    shell,
    when,
)
from fcon_server.setting_views import saved_text
from fcon_server.token_views import ConfirmView
from fcon_server.user_views import ADMINISTRATION

REGISTRY = Link("Registry", REGISTRY_PATH)
INDEXES_PATH = f"{REGISTRY_PATH}/indexes"  # where the form that adds an index posts
EDIT_FIELD, CHANGED_FIELD = "edit", "changed"
ADDED, REMOVED = (
    "added",
    "removed",
)  # `?changed=`: the page just after an index was added or removed; else a limit's name
MOST = 1_000_000  # the most a limit may be, in its unit, as the command line's
_MEGABYTE, _GIGABYTE = 1_000_000, 1_000_000_000


def remove_path(index: UUID) -> str:
    """Where an index's removal is confirmed, and where it posts."""
    return f"{INDEXES_PATH}/{index}/remove"


def limit_path(limit: str) -> str:
    """Where a limit's form posts."""
    return f"{REGISTRY_PATH}/limits/{limit}"


@dataclass(frozen=True)
class Limit:
    """A limit the page changes: its name, the unit it is typed in, its value now, and the change a number asks for."""

    text: str
    unit: str
    now: Callable[[ShownRegistry], int]
    change: Callable[[int], LimitsChange]
    shown: Callable[[int], str] = shown_bytes
    unit_size: int = 1


LIMITS = {
    "space": Limit(
        "Space for packages",
        "GB",
        lambda registry: registry.limits.quota_bytes,
        lambda number: LimitsChange(quota_bytes=number * _GIGABYTE),
        unit_size=_GIGABYTE,
    ),
    "file": Limit(
        "A package file's size",
        "MB",
        lambda registry: registry.limits.file_bytes,
        lambda number: LimitsChange(file_bytes=number * _MEGABYTE),
        unit_size=_MEGABYTE,
    ),
    "publishes": Limit(
        "Publishes an hour, for each token or user",
        "a number",
        lambda registry: registry.limits.publishes_per_hour,
        lambda number: LimitsChange(publishes_per_hour=number),
        str,
    ),
}


@dataclass(frozen=True)
class IndexLine:
    """An index as the page lists it: whether a user name and a password are set, never the password."""

    url: str
    credentials: str
    added: str
    remove_href: str


@dataclass(frozen=True)
class EditLimit:
    """The form that changes a limit, with the value typed or the one in force."""

    action: str
    version: int
    value: str
    unit: str
    cancel_href: str = REGISTRY_PATH


@dataclass(frozen=True)
class LimitLine:
    """A limit in force, what is used of it now, and its form or the address that opens it."""

    text: str
    now: str
    used: str
    edit_href: str
    editing: EditLimit | None


@dataclass(frozen=True)
class AddIndexForm:
    """The form that adds an index, with the address and user name typed; never a password."""

    url: str = ""
    username: str = ""
    action: str = INDEXES_PATH
    cancel_href: str = REGISTRY_PATH


@dataclass(frozen=True)
class RegistryAsked:
    """What the page shows besides the registry: the form to add an index, or the limit to edit with a value typed, a refusal, what was just changed."""

    adding: AddIndexForm | None = None
    edit: str = ""
    typed: str | None = None
    alert: str | None = None
    changed: str = ""


@dataclass(frozen=True)
class RegistryView:
    """The Registry page."""

    shell: Shell
    indexes: tuple[IndexLine, ...]
    limits: tuple[LimitLine, ...]
    adding: AddIndexForm | None
    add_href: str
    notice: str | None
    alert: str | None
    none_listed: str = f"No index is listed: libraries come from PyPI, {PYPI.url}."


def _credentials(index: ShownIndex) -> str:
    """Whether the index is asked with a user name and a password."""
    password = "password set" if index.has_password else "no password"
    if index.username is None:
        return password if index.has_password else "none"
    return f"{index.username}, {password}"


def _index_line(index: ShownIndex) -> IndexLine:
    """An index's row."""
    return IndexLine(
        index.url, _credentials(index), f"{when(index.added_at)} by {index.added_by}", remove_path(index.id)
    )


def _limit_line(name: str, limit: Limit, registry: ShownRegistry, asked: RegistryAsked) -> LimitLine:
    """A limit's row, its form open when the address asks."""
    now = limit.now(registry)
    editing = None
    if asked.edit == name:
        value = f"{now / limit.unit_size:g}" if asked.typed is None else asked.typed
        editing = EditLimit(limit_path(name), registry.limits_version, value, limit.unit)
    used = shown_bytes(registry.used_bytes) if name == "space" else ""
    return LimitLine(limit.text, limit.shown(now), used, address(REGISTRY_PATH, ((EDIT_FIELD, name),)), editing)


def _notice(changed: str) -> str | None:
    """The line after a change of what the address names."""
    if changed in LIMITS:
        text = LIMITS[changed].text
        return saved_text(text[0].lower() + text[1:])
    return {
        ADDED: "The package index is added: libraries are looked for there after the others.",
        REMOVED: "The package index is removed.",
    }.get(changed)


def registry_view(who: Who, registry: ShownRegistry, asked: RegistryAsked) -> RegistryView:
    """The Registry page as `asked`."""
    return RegistryView(
        shell(
            who,
            current=USERS_PATH,
            heading="Registry",
            path=REGISTRY_PATH,
            crumbs=(ADMINISTRATION, REGISTRY),
            tabs=ADMINISTRATION_TABS,
        ),
        tuple(_index_line(index) for index in registry.indexes),
        tuple(_limit_line(name, limit, registry, asked) for name, limit in LIMITS.items()),
        asked.adding,
        address(REGISTRY_PATH, ((ADD_FIELD, YES),)),
        _notice(asked.changed),
        asked.alert,
    )


def remove_view(who: Who, index: ShownIndex, *, is_only: bool) -> ConfirmView:
    """The page that confirms an index's removal, and says where libraries come from when none is left."""
    path = remove_path(index.id)
    says = [f"Libraries are no longer looked for at {index.url}. A password kept for it is deleted."]
    if is_only:
        says.append(
            f"It is the only one: libraries then come from PyPI, {PYPI.url}, which anyone can publish to. "
            "A library known only here is not found there, or is someone else's under the same name."
        )
    return ConfirmView(
        shell(
            who,
            current=USERS_PATH,
            heading="Remove a package index",
            path=path,
            crumbs=(ADMINISTRATION, REGISTRY, Link("Remove a package index", path)),
        ),
        tuple(says),
        ActionForm(path, "Remove", version=index.row_version, about=index.url),
        Link("Back to the registry", REGISTRY_PATH),
    )
