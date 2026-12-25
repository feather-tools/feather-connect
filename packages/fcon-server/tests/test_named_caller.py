"""A user named on the server's command line, as the caller of a command (reseal-secrets, design decision 1)."""

import pytest

from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.managing import NoSuchUserError, disable_user
from fcon_server.users.named_caller import named_caller
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tokens import UserDisabledError

pytestmark = pytest.mark.database


def add(store: Store, context: Context, name: str, role: Role) -> None:
    add_user(store, Caller(context, Role.ADMINISTRATOR), NewUser(name, "blue-harbour-lamp", role))


@pytest.mark.parametrize("role", [Role.ADMINISTRATOR, Role.OPERATOR])
def test_the_named_user_is_the_caller_with_their_own_role(store: Store, tenant: Context, role: Role):
    add(store, tenant, "first", Role.ADMINISTRATOR)  # the first user is always one
    add(store, tenant, "ann", role)

    caller = named_caller(store, tenant, " Ann ")

    assert caller.role is role
    assert caller.context.actor.startswith("user:")
    assert (caller.context.tenant_id, caller.context.request_id) == (tenant.tenant_id, tenant.request_id)


def test_a_name_no_user_has_is_refused(store: Store, tenant: Context):
    with pytest.raises(NoSuchUserError):
        named_caller(store, tenant, "nobody")


def test_a_disabled_user_is_refused(store: Store, tenant: Context):
    add(store, tenant, "ann", Role.ADMINISTRATOR)
    add(store, tenant, "ben", Role.ADMINISTRATOR)
    disable_user(store, SystemClock(), Caller(tenant, Role.ADMINISTRATOR), "ben")

    with pytest.raises(UserDisabledError):
        named_caller(store, tenant, "ben")


def test_a_developer_still_kept_is_an_operator(store: Store, tenant: Context):
    add(store, tenant, "dee", Role.OPERATOR)
    with store.transaction(tenant) as tx:
        tx.execute("UPDATE fcon.user SET role = 'developer' WHERE tenant_id = %(tenant_id)s AND name = 'dee'")

    assert named_caller(store, tenant, "dee").role is Role.OPERATOR
