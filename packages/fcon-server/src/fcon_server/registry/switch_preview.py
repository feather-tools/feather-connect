"""What a switch would change, for its confirmation page (packages-flows-workers-pages, design decision 3).

`preview_switch` reads, without locks and without writing, the package's flows as its code
declares them now and as the version asked for declares them, matched by their catalog entries:
one in both stays, or is renamed; one only in the version is added; one only in the code now is
dropped. With them every switch-on check the version fails (`switch_readiness`), and the state
row's version, which the confirmation sends back. The switch itself checks again on locked rows.
"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fcon_server.registry.switch_readiness import ASKED_VERSION, AskedVersion, Problem, problems_of
from fcon_server.registry.switching import SWITCHING, read_package
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

type Change = Literal["added", "dropped", "renamed", "stays"]
_ORDER: tuple[Change, ...] = ("added", "dropped", "renamed", "stays")


@dataclass(frozen=True)
class FlowChange:
    """What the switch does to one flow, by its name after it (a dropped one, by its name now); whether it is then on.

    `was` is a renamed flow's name now.
    """

    name: str
    change: Change
    is_on: bool
    was: str | None = None


@dataclass(frozen=True)
class SwitchPreview:
    """A switch asked for: what serves now, what each flow becomes, and what stops it.

    `already`: the version is on, or on its way, and nothing is left to confirm. `read_version`
    is the package's state row's version, 0 before its first switch. `replaces` is the version of
    a switch in progress or failed that this one would take the place of.
    """

    package: str
    version: str
    live: str | None
    already: Literal["on", "on its way"] | None
    read_version: int
    flows: tuple[FlowChange, ...]
    problems: tuple[Problem, ...]
    replaces: str | None = None


@dataclass(frozen=True)
class _StateVersion:
    """A state row's version."""

    row_version: int


@dataclass(frozen=True)
class _Flow:
    """A flow of the code now, of the version asked for, or of both: its names there, and whether it is on after the switch."""

    entry_id: UUID
    name_now: str | None
    name_then: str | None
    is_on: bool


_STATE_VERSION = (
    "SELECT row_version FROM fcon.package_state WHERE tenant_id = %(tenant_id)s AND package_id = %(package_id)s"
)
# A flow's `on` after the switch: the operator's, else the version's code's, else off (`known_settings`).
_FLOWS = """
    SELECT entry.id AS entry_id, CASE WHEN entry.is_in_code THEN entry.name END AS name_now,
        coming.name AS name_then,
        coalesce(coalesce(operator.value, coming.definition -> 'settings' ->> 'on') = 'on', false) AS is_on
    FROM fcon.catalog_entry AS entry
    LEFT JOIN (
        fcon.catalog_definition AS coming
        JOIN fcon.package_version AS kept ON kept.tenant_id = coming.tenant_id AND kept.id = coming.package_version_id
    ) ON coming.tenant_id = %(tenant_id)s AND kept.tenant_id = %(tenant_id)s AND coming.entry_id = entry.id
        AND kept.package = %(package)s AND kept.version = %(version)s
    LEFT JOIN fcon.operator_setting AS operator
        ON operator.tenant_id = %(tenant_id)s AND operator.entry_id = entry.id AND operator.setting = 'on'
    WHERE entry.tenant_id = %(tenant_id)s AND entry.kind = 'flow' AND entry.package = %(package)s
        AND (entry.is_in_code OR coming.name IS NOT NULL)
"""


def _change_of(flow: _Flow) -> FlowChange:
    """What the switch does to `flow`."""
    if flow.name_then is None:
        return FlowChange(str(flow.name_now), "dropped", is_on=False)
    if flow.name_now is None:
        return FlowChange(flow.name_then, "added", flow.is_on)
    if flow.name_now != flow.name_then:
        return FlowChange(flow.name_then, "renamed", flow.is_on, was=flow.name_now)
    return FlowChange(flow.name_then, "stays", flow.is_on)


def _flows(tx: Transaction, row: AskedVersion) -> tuple[FlowChange, ...]:
    """What the switch does to each flow of the package: added first, then dropped, renamed and staying, each by name."""
    changes = [
        _change_of(flow) for flow in tx.fetch_all(_Flow, _FLOWS, {"package": row.package, "version": row.version})
    ]
    return tuple(sorted(changes, key=lambda each: (_ORDER.index(each.change), each.name)))


def preview_switch(store: Store, caller: Caller, package: str, version: str) -> SwitchPreview:
    """What switching the package to the version would change and what stops it, for an operator or above.

    Raises `NotAllowedError` (audited), and `NotFoundError` for a version not published here.
    """
    require(store, caller, Action.SEE_PACKAGE_VERSIONS)
    with store.transaction(caller.context) as tx:
        row = tx.fetch_one(AskedVersion, ASKED_VERSION, {"package": package, "version": version})
        if row is None or row.state == "incomplete":
            raise NotFoundError
        # Read first: a switch moved in between is then refused at this version, never overwritten unseen.
        state = tx.fetch_one(_StateVersion, _STATE_VERSION, {"package_id": row.package_id})
        now = read_package(tx, package)
        assert now is not None  # noqa: S101 - its version was just read, and no package is ever removed
        on_its_way = now.state == SWITCHING and now.target == version
        already = "on its way" if on_its_way else "on" if now.live == version else None
        return SwitchPreview(
            package,
            version,
            now.live,
            already,
            0 if state is None else state.row_version,
            () if already else _flows(tx, row),
            () if already else tuple(problems_of(tx, row, now.live)),
            None if already or now.target == version else now.target,
        )
