"""A user named on the server's command line, as the caller of a command (reseal-secrets, design decision 1).

`fcon secrets reseal --by <user>` calls `named_caller`, so its audit record says which person ran it
and the role checked is theirs. The name is not proved: whoever has the server's shell could do
anything with its database anyway. Nothing that a request reaches may call this.
"""

from dataclasses import dataclass, replace
from uuid import UUID

from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.managing import DISABLED, NoSuchUserError
from fcon_server.users.rights import Caller, role_kept
from fcon_server.users.rules import normal_name
from fcon_server.users.tokens import UserDisabledError


@dataclass(frozen=True)
class _User:
    """The user's id, state and role."""

    id: UUID
    state: str
    role: str


_USER = "SELECT id, state, role FROM fcon.user WHERE tenant_id = %(tenant_id)s AND name = %(name)s"


def named_caller(store: Store, context: Context, name: str) -> Caller:
    """The user `name` of the context's tenant as a caller, with their own role.

    Raises `NoSuchUserError`, and `UserDisabledError` for a user who is disabled.
    """
    typed = normal_name(name)
    with store.transaction(context) as tx:
        user = tx.fetch_one(_User, _USER, {"name": typed})
    if user is None:
        raise NoSuchUserError(typed)
    if user.state == DISABLED:
        raise UserDisabledError(typed)
    return Caller(replace(context, actor=f"user:{user.id}"), role_kept(user.role))
