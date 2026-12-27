"""What an operator's edit does to a side whose operator chooses how it signs in (http-connector design decisions 1 and 3; ADR 0057).

Called by `changing` inside the transaction that changes one of the fields a connection's
`SignInChoice` names. `hold_choice` finds the side the name is part of, locks its token row, which
every edit of a side takes first (`sign_in_edits.lock_side`), and reads what the side holds before
the edit. Then:

- another kind removes the secrets of the old one, and any other secret the new one doesn't use,
  audited "another kind of sign-in was chosen";
- another address removes each secret that was not saved for it, audited "the address changed": no
  secret goes to an address it wasn't typed for;
- a setting the side can't sign in with is refused (`sign_in_choices.problem_with`);
- a secret is kept with the fingerprint of the addresses it goes to;
- the side's shared token starts afresh, as after any edit of an OAuth2 sign-in.

Never reads or logs a secret's value.
"""

from dataclasses import dataclass

from fcon_sdk.kit.sign_in import OAuth2
from fcon_server.connections.named import SIDES, NamedConnection
from fcon_server.connections.refusals import CannotSignInError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_choices import (
    ChoiceSide,
    ChoiceValues,
    addresses_for,
    choice_side,
    option_of,
    problem_with,
    read_choice,
)
from fcon_server.connections.sign_in_edits import (
    ADDRESS_CHANGED,
    SideRow,
    lock_side,
    remove_secret,
    start_afresh,
    take_refresh_token,
)
from fcon_server.connections.tokens import NO_NEW_REFRESH
from fcon_server.store.transaction import Transaction

KIND_CHANGED = "another kind of sign-in was chosen"  # the reason on the audit record of the secrets it removes


def _refresh_tokens(side: ChoiceSide) -> set[str]:
    """The fields that hold a refresh token in any kind the side offers."""
    ways = side.choice.kinds.values()
    return {each.refresh_token for each in ways if isinstance(each, OAuth2) and each.refresh_token is not None}


def _removed(side: ChoiceSide, before: ChoiceValues, after: ChoiceValues) -> dict[str, str]:
    """The secret fields an edit removes, each with the reason: the old kind's, then those saved for another address."""
    old, new = option_of(side.choice, before.settings), option_of(side.choice, after.settings)
    removed: dict[str, str] = {}
    for name, kept in after.secrets.items():
        if old != new and (name in side.secrets_of(old) or name not in side.secrets_of(new)):
            removed[name] = KIND_CHANGED
        elif kept.addresses_fingerprint != addresses_for(side, after.settings, name):
            removed[name] = ADDRESS_CHANGED
    return removed


@dataclass(frozen=True)
class HeldChoice:
    """A side an edit changes one field of: its token row locked, and what the side held before the edit."""

    side: ChoiceSide
    field: str
    row: SideRow
    before: ChoiceValues

    @property
    def addresses(self) -> str:
        """The fingerprint of the addresses the secret being set goes to."""
        return addresses_for(self.side, self.before.settings, self.field)

    def setting_edited(self, tx: Transaction, *, allow_http: bool) -> None:
        """Removes the secrets the setting just set or cleared leaves behind, and starts the side afresh.

        Raises `CannotSignInError` for a setting the side can't sign in with; `allow_http` is the
        development setting.
        """
        side, after = self.side, read_choice(tx, self.side)
        problem = problem_with(side.choice, after.settings, allow_http=allow_http)
        if problem is not None:
            raise CannotSignInError(problem)
        removed = _removed(side, self.before, after)
        for name, reason in removed.items():
            remove_secret(tx, side.connection, side.stored(name), reason)
        # The refresh token the system gave goes with the kind or the address it was given for; one
        # an operator already typed for the new kind stays, its hash with it.
        kept = _refresh_tokens(side) & (set(after.secrets) - set(removed))
        start_afresh(tx, self.row, NO_NEW_REFRESH if self._has_moved(after) and not kept else {})

    def _has_moved(self, after: ChoiceValues) -> bool:
        """Whether the side signs in by another kind, or at other addresses, than before the edit."""
        choice = self.side.choice
        named = {choice.kind, choice.base_url}
        named |= {each.token_url for each in choice.kinds.values() if isinstance(each, OAuth2)}
        return any(self.before.settings[name] != after.settings[name] for name in named)

    def secret_edited(self, tx: Transaction, value: str, key: EncryptionKey) -> None:
        """Starts the side afresh as one of its secrets is set to `value`, before it is written; a refresh token is one side's only."""
        if self.field in _refresh_tokens(self.side):
            take_refresh_token(tx, self.row, value, key)
        else:
            start_afresh(tx, self.row, {})


def hold_choice(tx: Transaction, connection: NamedConnection | None, name: str) -> HeldChoice | None:
    """The side whose choice of sign-in the setting or secret `name` is part of, its row locked; None when it is none's."""
    named = name.partition(".")[0]
    if connection is None or connection.sign_in is None or named not in SIDES:
        return None
    side = choice_side(connection.sign_in, named)
    if side is None:
        return None
    field = next((each for each in side.fields() if side.stored(each) == name), None)
    if field is None:
        return None
    row = lock_side(tx, side.connection, side.side)
    return HeldChoice(side, field, row, read_choice(tx, side))
