"""Rights, checked in one place (design point 2, ADR 0016).

`RIGHTS` maps each action to the least role it needs, and `require` checks a caller against it,
in the service layer that the dashboard, the API and the command line all call. The role is read
fresh on each request. A refusal is audited against the tenant, as the caller (design point 11).
Deciding holds needs a grant besides the role (delivery-ledger, design decision 9):
`require_hold_approver`. A token that may only publish is refused every action but publishing,
whatever its role (package-registry, design decision 7).

The developer role is retired (ADR 0052): `role_given` refuses it from a form or a command, and
`role_kept` reads it in the database as an operator's.
"""

from dataclasses import dataclass
from enum import StrEnum

from fcon_server.store.context import Context
from fcon_server.store.tables import TENANT
from fcon_server.store.transaction import Store

ONLY_PUBLISH = "the token may only publish"  # a publishing token's refusal (package-registry, spec)
_RETIRED = "developer"  # the role there is no longer (ADR 0052)


class Role(StrEnum):
    """A user's role, from the least to the most; each has every right of the ones before it."""

    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMINISTRATOR = "administrator"

    @property
    def rank(self) -> int:
        """The role's place, from 0 for a viewer up to the administrator's."""
        return list(Role).index(self)


class RetiredRoleError(Exception):
    """The role someone gives is the developer's, which is retired."""

    def __init__(self) -> None:
        super().__init__("the developer role is retired: give the operator role instead")


def role_given(text: str) -> Role:
    """The role someone gives, in a form or a command.

    Raises `RetiredRoleError` for the developer's, and `ValueError` for any other text that is no role.
    """
    if text == _RETIRED:
        raise RetiredRoleError
    return Role(text)


def role_kept(text: str) -> Role:
    """The role the database keeps, a developer's read as an operator's.

    During an upgrade the version before may still write one after the rows were changed: that
    person must still get in.
    """
    return Role.OPERATOR if text == _RETIRED else Role(text)


class Action(StrEnum):
    """Something a caller may be allowed to do, as `RIGHTS` names it."""

    SEE_OVERVIEW = "see the overview"
    MANAGE_USERS = "manage users"
    SEE_SETTINGS = "see settings"
    CHANGE_SETTINGS = "change settings"
    RECORD_CATALOG = "record the catalog"
    # The server commands (server-commands, design decisions 1, 5 and 6).
    SEE_RUNS = "see runs"
    RETRY_TASKS = "retry tasks"
    # The run actions of the dashboard's pages (run-actions, design decision 1).
    RUN_FLOWS = "start and cancel runs"
    CHECK_PROJECT = "check a project"
    MANAGE_TOKENS = "manage API tokens"
    # The delivery ledger (delivery-ledger, design decision 9), with the approver grant besides.
    DECIDE_HOLDS = "decide holds"
    # A connection's values (connection-secrets, design § Threats).
    SEE_CONNECTIONS = "see connections"
    CHANGE_CONNECTIONS = "change connections"
    TEST_CONNECTIONS = "test connections"
    # A budget's limits (call-budgets, design decision 2); seeing them is seeing settings.
    CHANGE_BUDGETS = "change budgets"
    # The package registry (package-registry, design decisions 6 and 7).
    PUBLISH = "publish package versions"
    MANAGE_REGISTRY = "manage the package registry"
    # Sealing every stored secret again under a new key (reseal-secrets, design § Threats).
    RESEAL_SECRETS = "seal the secrets again"
    # Installing, withdrawing and uninstalling (package-install, design decision 5).
    INSTALL_VERSIONS = "install package versions"
    WITHDRAW_VERSIONS = "withdraw package versions"
    UNINSTALL_VERSIONS = "uninstall package versions"
    # Switching a package's version, and seeing each package's (package-switch, design decision 7).
    SWITCH_VERSIONS = "switch package versions"
    SEE_PACKAGES = "see packages"
    # The dashboard's Packages and Flows pages (packages-flows-workers-pages, design decision 1).
    SEE_PACKAGE_VERSIONS = "see package versions"
    SEE_FLOWS = "see flows"
    # Whether package hosts run unisolated, for the dashboard's warning (host-isolation, design decision 8).
    SEE_HOST_ISOLATION = "see whether package hosts run unisolated"
    # The routes' deliveries, the set-aside records, the stored data and the audit log (dashboard-pages, design decision 1).
    SEE_DELIVERIES = "see deliveries"
    ACT_ON_SET_ASIDE = "send set-aside records again or dismiss them"
    ACT_ON_DELIVERIES = "skip, supersede, replay or reverse deliveries, or correct a destination's id"
    SEE_STORED_DATA = "see stored data"
    SEE_AUDIT_LOG = "see the audit log"
    # Syncing records by id, and force pushing them (sync-by-id, design § Threats).
    SYNC_RECORDS = "sync records by id"


RIGHTS = {
    Action.SEE_OVERVIEW: Role.VIEWER,
    Action.MANAGE_USERS: Role.ADMINISTRATOR,
    Action.SEE_SETTINGS: Role.VIEWER,
    Action.CHANGE_SETTINGS: Role.OPERATOR,
    Action.RECORD_CATALOG: Role.OPERATOR,
    Action.SEE_RUNS: Role.VIEWER,
    Action.RETRY_TASKS: Role.OPERATOR,
    Action.RUN_FLOWS: Role.OPERATOR,
    Action.CHECK_PROJECT: Role.OPERATOR,
    Action.MANAGE_TOKENS: Role.ADMINISTRATOR,
    Action.DECIDE_HOLDS: Role.OPERATOR,
    Action.SEE_CONNECTIONS: Role.OPERATOR,
    Action.CHANGE_CONNECTIONS: Role.OPERATOR,
    Action.TEST_CONNECTIONS: Role.OPERATOR,
    Action.CHANGE_BUDGETS: Role.OPERATOR,
    Action.PUBLISH: Role.OPERATOR,
    Action.MANAGE_REGISTRY: Role.ADMINISTRATOR,
    Action.RESEAL_SECRETS: Role.ADMINISTRATOR,
    Action.INSTALL_VERSIONS: Role.OPERATOR,
    Action.WITHDRAW_VERSIONS: Role.OPERATOR,
    Action.UNINSTALL_VERSIONS: Role.OPERATOR,
    Action.SWITCH_VERSIONS: Role.OPERATOR,
    Action.SEE_PACKAGES: Role.VIEWER,
    Action.SEE_PACKAGE_VERSIONS: Role.OPERATOR,
    Action.SEE_FLOWS: Role.OPERATOR,
    Action.SEE_HOST_ISOLATION: Role.OPERATOR,
    Action.SEE_DELIVERIES: Role.OPERATOR,
    Action.ACT_ON_SET_ASIDE: Role.OPERATOR,
    Action.ACT_ON_DELIVERIES: Role.OPERATOR,
    Action.SEE_STORED_DATA: Role.VIEWER,
    Action.SEE_AUDIT_LOG: Role.ADMINISTRATOR,
    Action.SYNC_RECORDS: Role.OPERATOR,
}


@dataclass(frozen=True)
class Caller:
    """Who asks: the request's or command's context, the role it acts with, and whether it may see personal data.

    `may_see_personal_data` is an API token's grant (server-commands, design decision 1);
    `may_decide_holds` the approver grant, a token's and its user's both (delivery-ledger, decision 9);
    `may_only_publish` a publishing token's scope (package-registry, design decision 7).
    """

    context: Context
    role: Role
    may_see_personal_data: bool = False
    may_decide_holds: bool = False
    may_only_publish: bool = False


class NotAllowedError(Exception):
    """The caller's role is below the one the action needs."""

    def __init__(self, action: Action) -> None:
        super().__init__(f"not allowed to {action}")
        self.action = action

    @property
    def needs(self) -> str:
        """The least role the action needs, as a sentence: "only an operator or above may retry tasks"."""
        least = RIGHTS[self.action]
        article = "an" if least.value[0] in "aeiou" else "a"
        return f"only {article} {least} or above may {self.action}"


class MayOnlyPublishError(NotAllowedError):
    """The caller is a token that may only publish, and the action is not publishing."""

    def __init__(self, action: Action) -> None:  # noqa: PLW0231  # its own message, not the role's
        Exception.__init__(self, ONLY_PUBLISH)
        self.action = action

    @property
    def needs(self) -> str:
        """Why the action is refused, whatever the role: "the token may only publish"."""
        return ONLY_PUBLISH


class GrantMissingError(Exception):
    """The caller's role is enough, but it lacks the grant the action needs besides."""


def _refuse(store: Store, caller: Caller, refused: Exception) -> None:
    """Writes a `refused` audit record against the tenant, saying why, in a transaction of its own."""
    with store.transaction(caller.context) as tx:
        tx.refuse(TENANT, "", str(refused))


def require_hold_approver(store: Store, caller: Caller) -> None:
    """Refuses a caller below an operator, or without the approver grant, as `require` refuses one.

    Raises `NotAllowedError`, or `GrantMissingError` saying the right is missing, each audited.
    """
    require(store, caller, Action.DECIDE_HOLDS)
    if not caller.may_decide_holds:
        refused = GrantMissingError("deciding holds needs the right to decide holds")
        _refuse(store, caller, refused)
        raise refused


def require(store: Store, caller: Caller, action: Action) -> None:
    """Refuses a caller whose role is below the least one `action` needs, or that may only publish another action.

    Raises `NotAllowedError`, or `MayOnlyPublishError` for a publishing token, after writing a
    `refused` audit record against the tenant, in a transaction of its own.
    """
    refused = None
    if caller.may_only_publish and action is not Action.PUBLISH:
        refused = MayOnlyPublishError(action)
    elif caller.role.rank < RIGHTS[action].rank:
        refused = NotAllowedError(action)
    if refused is not None:
        _refuse(store, caller, refused)
        raise refused
