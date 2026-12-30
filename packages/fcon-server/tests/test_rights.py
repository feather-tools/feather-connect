"""Rights are checked in one place (design point 2, ADR 0016).

A table maps each action to the least role it needs, and a refusal is audited.
"""

from collections.abc import Callable
from dataclasses import replace

import psycopg
import pytest

from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import (
    RIGHTS,
    Action,
    Caller,
    GrantMissingError,
    MayOnlyPublishError,
    NotAllowedError,
    RetiredRoleError,
    Role,
    require,
    require_hold_approver,
    role_given,
    role_kept,
)

CONTEXT = Context(tenant_id="default", actor="user:1", request_id="r-1")
# An allowed action never reaches the database.
NO_DATABASE = Store(
    OneConnectionEach("postgresql://nobody:secret@127.0.0.1:9/nowhere", "fcon-test"), SystemClock(), new_id
)


def test_the_roles_rise_from_viewer_to_administrator():
    assert sorted(Role, key=lambda role: role.rank) == [
        Role.VIEWER,
        Role.OPERATOR,
        Role.ADMINISTRATOR,
    ]


@pytest.mark.parametrize("read", [role_given, role_kept])
@pytest.mark.parametrize("role", list(Role))
def test_a_role_is_read_as_itself(read: Callable[[str], Role], role: Role):
    assert read(role.value) is role


@pytest.mark.parametrize("read", [role_given, role_kept])
def test_a_text_that_is_no_role_is_refused(read: Callable[[str], Role]):
    with pytest.raises(ValueError, match="king"):
        read("king")


def test_the_developer_role_given_is_refused_saying_what_to_give():
    with pytest.raises(RetiredRoleError, match="^the developer role is retired: give the operator role instead$"):
        role_given("developer")


def test_a_developer_the_database_keeps_is_an_operator():
    assert role_kept("developer") is Role.OPERATOR


def test_every_action_names_the_least_role_it_needs():
    assert set(RIGHTS) == set(Action)


@pytest.mark.parametrize(
    ("action", "least"),
    [
        (Action.SEE_STORED_DATA, Role.VIEWER),
        (Action.SEE_DELIVERIES, Role.OPERATOR),
        (Action.ACT_ON_SET_ASIDE, Role.OPERATOR),
        (Action.ACT_ON_DELIVERIES, Role.OPERATOR),
        (Action.SEE_AUDIT_LOG, Role.ADMINISTRATOR),
    ],
)
def test_the_dashboards_pages_by_subject_need(action: Action, least: Role):
    assert RIGHTS[action] is least


def test_a_role_at_the_least_one_is_allowed():
    require(NO_DATABASE, Caller(CONTEXT, Role.VIEWER), Action.SEE_OVERVIEW)


def test_a_higher_role_is_allowed():
    require(NO_DATABASE, Caller(CONTEXT, Role.ADMINISTRATOR), Action.SEE_OVERVIEW)


@pytest.mark.database
def test_a_lower_role_is_refused(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        require(store, Caller(tenant, Role.OPERATOR), Action.MANAGE_USERS)


@pytest.mark.database
def test_a_refusal_is_audited_as_refused_against_the_tenant(store: Store, tenant: Context, database_url: str):
    caller = Caller(replace(tenant, actor="user:7"), Role.VIEWER)

    with pytest.raises(NotAllowedError):
        require(store, caller, Action.MANAGE_USERS)

    with psycopg.connect(database_url) as connection:
        records = connection.execute(
            "SELECT table_name, row_key, created_by, reason FROM fcon.audit"
            " WHERE tenant_id = %s AND action = 'refused'",
            (tenant.tenant_id,),
        ).fetchall()
    assert records == [("fcon.tenant", tenant.tenant_id, "user:7", "not allowed to manage users")]


@pytest.mark.parametrize(
    ("action", "least"),
    [
        ("SEE_SETTINGS", Role.VIEWER),
        ("CHANGE_SETTINGS", Role.OPERATOR),
        ("RECORD_CATALOG", Role.OPERATOR),
    ],
    ids=["see-settings", "change-settings", "record-the-catalog"],
)
def test_the_catalogs_actions_need_their_least_role(action: str, least: Role):
    assert RIGHTS[Action[action]] == least


@pytest.mark.database
def test_a_viewer_cannot_change_settings(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        require(store, Caller(tenant, Role.VIEWER), Action.CHANGE_SETTINGS)


@pytest.mark.database
@pytest.mark.parametrize("action", [Action.RECORD_CATALOG, Action.CHECK_PROJECT])
def test_a_viewer_cannot_do_what_once_needed_a_developer(store: Store, tenant: Context, action: Action):
    with pytest.raises(NotAllowedError):
        require(store, Caller(tenant, Role.VIEWER), action)


@pytest.mark.parametrize(
    ("action", "least"),
    [
        (Action.SEE_RUNS, Role.VIEWER),
        (Action.RETRY_TASKS, Role.OPERATOR),
        (Action.RUN_FLOWS, Role.OPERATOR),
        (Action.CHECK_PROJECT, Role.OPERATOR),
        (Action.MANAGE_TOKENS, Role.ADMINISTRATOR),
        (Action.CHANGE_BUDGETS, Role.OPERATOR),
    ],
    ids=lambda each: str(each),
)
def test_each_server_command_needs_its_role(action: Action, least: Role):
    """server-commands, design decisions 1, 5 and 6."""
    assert RIGHTS[action] is least


def test_a_refusal_names_the_least_role_the_action_needs():
    assert NotAllowedError(Action.RETRY_TASKS).needs == "only an operator or above may retry tasks"


def test_a_caller_may_not_see_personal_data_unless_granted():
    assert Caller(CONTEXT, Role.OPERATOR).may_see_personal_data is False


def test_an_operator_with_the_approver_grant_may_decide_holds():
    require_hold_approver(NO_DATABASE, Caller(CONTEXT, Role.OPERATOR, may_decide_holds=True))


@pytest.mark.database
def test_a_viewer_with_the_approver_grant_decides_no_holds(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        require_hold_approver(store, Caller(tenant, Role.VIEWER, may_decide_holds=True))


@pytest.mark.database
def test_an_operator_without_the_grant_is_refused_naming_the_right(store: Store, tenant: Context):
    with pytest.raises(GrantMissingError, match="deciding holds needs the right to decide holds"):
        require_hold_approver(store, Caller(tenant, Role.OPERATOR))


@pytest.mark.database
def test_a_refusal_for_a_missing_grant_is_audited(store: Store, tenant: Context, database_url: str):
    with pytest.raises(GrantMissingError):
        require_hold_approver(store, Caller(tenant, Role.OPERATOR))

    with psycopg.connect(database_url) as connection:
        reasons = connection.execute(
            "SELECT reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'", [tenant.tenant_id]
        ).fetchall()
    assert reasons == [("deciding holds needs the right to decide holds",)]


def test_publishing_needs_an_operator():
    """package-registry, design decision 7: roles are ranked, so an operator or above publishes."""
    assert RIGHTS[Action.PUBLISH] is Role.OPERATOR


def test_managing_the_registry_needs_an_administrator():
    """package-registry, design decision 6: indexes and limits are set on the server's machine."""
    assert RIGHTS[Action.MANAGE_REGISTRY] is Role.ADMINISTRATOR


@pytest.mark.parametrize("action", [Action.INSTALL_VERSIONS, Action.WITHDRAW_VERSIONS, Action.UNINSTALL_VERSIONS])
def test_installing_withdrawing_and_uninstalling_need_an_operator(action: Action):
    """package-install, design decision 5: an operator or above."""
    assert RIGHTS[action] is Role.OPERATOR


def test_switching_needs_an_operator_and_seeing_packages_a_viewer():
    """package-switch, design decision 7: switch, cancel and restart, an operator or above; the listing, a viewer."""
    assert (RIGHTS[Action.SWITCH_VERSIONS], RIGHTS[Action.SEE_PACKAGES]) == (Role.OPERATOR, Role.VIEWER)


def test_a_viewers_refusal_to_install_says_it_needs_an_operator():
    assert NotAllowedError(Action.INSTALL_VERSIONS).needs == "only an operator or above may install package versions"


def test_a_caller_that_may_only_publish_may_publish():
    require(NO_DATABASE, Caller(CONTEXT, Role.OPERATOR, may_only_publish=True), Action.PUBLISH)


def test_a_refusal_of_a_publishing_token_says_it_may_only_publish():
    assert MayOnlyPublishError(Action.SEE_RUNS).needs == "the token may only publish"


@pytest.mark.database
def test_a_caller_that_may_only_publish_is_refused_every_other_action(store: Store, tenant: Context):
    with pytest.raises(MayOnlyPublishError, match="the token may only publish"):
        require(store, Caller(tenant, Role.OPERATOR, may_only_publish=True), Action.SEE_RUNS)


@pytest.mark.database
def test_a_publishing_tokens_refusal_is_audited(store: Store, tenant: Context, database_url: str):
    caller = Caller(replace(tenant, actor="token:7"), Role.OPERATOR, may_only_publish=True)

    with pytest.raises(MayOnlyPublishError):
        require(store, caller, Action.SEE_OVERVIEW)

    with psycopg.connect(database_url) as connection:
        records = connection.execute(
            "SELECT created_by, reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'",
            (tenant.tenant_id,),
        ).fetchall()
    assert records == [("token:7", "the token may only publish")]


@pytest.mark.database
def test_a_viewer_cannot_publish(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError, match="publish"):
        require(store, Caller(tenant, Role.VIEWER), Action.PUBLISH)


@pytest.mark.parametrize("action", [Action.SEE_PACKAGE_VERSIONS, Action.SEE_FLOWS])
def test_the_packages_and_flows_pages_need_an_operator(action: Action):
    """packages-flows-workers-pages, design decision 1: `fcon packages` stays a viewer's."""
    assert RIGHTS[action] is Role.OPERATOR
