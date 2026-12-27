"""Saving how a side signs in, whole or not at all: the page's one Save (http-connector design decision 3; ADR 0057).

`choose_sign_in` takes a side's kind, address, values and the versions the page read, and saves
them in one transaction under the side's lock, each changed value with its own version and audit
record and the one reason, through the same changes the command line makes one at a time
(`changing`). The side is judged as it will be, once, never half written. The kind and its plain
values are kept even where the code gives the same, so a later version's other default changes
nothing of a choice an operator saved. A refusal rolls everything back and is audited, naming what to give:

- no kind, no address, one that isn't https for a side that signs in, a value the kind needs left
  empty, no reason;
- a secret left empty keeps the one kept, unless the kind changed (the old kind's are removed) or
  the address did, or the token address: no secret goes to an address it wasn't typed for;
- a value changed by someone else since the page read it.

Only the chosen kind's values are taken. Never logs, audits or gives back a secret's value.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from fcon_sdk.kit.sign_in import OAuth2
from fcon_server.connections.changing import (
    SET,
    Changed,
    Target,
    check_reason,
    erase_setting,
    named_in,
    run_change,
    set_secret_in,
    write_setting,
)
from fcon_server.connections.choice_edits import HeldChoice
from fcon_server.connections.named import NamedConnection, side_name
from fcon_server.connections.refusals import CannotSignInError, ChangedSinceReadError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_choices import (
    GIVE_THE_ADDRESS,
    ChoiceSide,
    ChoiceValues,
    addresses_for,
    choice_side,
    option_of,
    problem_with,
    read_choice,
    unmet,
)
from fcon_server.connections.sign_in_edits import SideRow, lock_side
from fcon_server.connections.sign_in_values import listed
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller


@dataclass(frozen=True)
class SideChoice:
    """What a page's Save asks for: the side, the kind (`option`), the address, the kind's values and the versions read.

    `values` are by the name each setting or secret is set by, without its side ("header",
    "api-key"); an empty one was left empty, and a plain one is taken without the spaces around it. `versions` are by the same names, for every field of
    the choice, 0 for one never set.
    """

    connection: str
    side: str
    option: str
    base_url: str
    values: Mapping[str, str] = field(repr=False)  # secrets among them
    versions: Mapping[str, int]


@dataclass(frozen=True)
class _Saving:
    """A Save under way, checked against what the side holds: `typed` is by the connection's field, the chosen kind's alone.

    `row` is the side's token row, locked.
    """

    connection: NamedConnection
    side: ChoiceSide
    row: SideRow
    chosen: SideChoice
    held: ChoiceValues
    typed: Mapping[str, str]

    def settings(self) -> dict[str, str | None]:
        """The side's settings as they will be."""
        side = self.side
        plain = {name: value or side.default(name) for name, value in self.typed.items() if not side.is_secret(name)}
        return {**self.held.settings, **plain}


def _saving(tx: Transaction, chosen: SideChoice) -> _Saving:
    """The side's lock taken, then what it holds, at the versions the page read.

    Raises `CannotSignInError` for a connection that offers no choice, and `ChangedSinceReadError`.
    """
    connection = named_in(tx, chosen.connection)
    side = None if connection.sign_in is None else choice_side(connection.sign_in, chosen.side)
    if side is None:
        raise CannotSignInError(f"{chosen.connection} offers no choice of how a side signs in")
    row = lock_side(tx, side.connection, side.side)
    held = read_choice(tx, side)
    for name in side.fields():
        if held.versions.get(side.stored(name), 0) != chosen.versions.get(side.own_name(name), 0):
            raise ChangedSinceReadError(side.connection, side.stored(name))
    choice = side.choice
    way = choice.kinds.get(chosen.option)
    if way is None:
        raise CannotSignInError("choose how this side signs in")
    names = way.named_fields() if isinstance(way, OAuth2) else way.fields().values()
    given = {name: chosen.values.get(side.own_name(name), "") for name in names}
    typed = {name: value if side.is_secret(name) else value.strip() for name, value in given.items()}
    typed |= {choice.kind: chosen.option, choice.base_url: chosen.base_url}
    return _Saving(connection, side, row, chosen, held, typed)


def _refuse_incomplete(saving: _Saving, *, allow_http: bool) -> None:
    """Raises `CannotSignInError` for a choice the side can't sign in with: what to give, or why it can't be used."""
    side, held, settings = saving.side, saving.held, saving.settings()
    if not settings[side.choice.base_url]:
        raise CannotSignInError(GIVE_THE_ADDRESS)
    if (problem := problem_with(side.choice, settings, allow_http=allow_http)) is not None:
        raise CannotSignInError(problem)
    is_same_kind = option_of(side.choice, held.settings) == saving.chosen.option
    typed = {name for name, value in saving.typed.items() if value and side.is_secret(name)}
    saved_for = dict(held.saved_for) if is_same_kind else {}
    saved_for |= {name: addresses_for(side, settings, name) for name in typed}
    found = unmet(side, settings, saved_for)
    lacks = [each.words for each in found if not each.is_for_another_address]
    again = [each.words for each in found if each.is_for_another_address]
    if lacks:
        raise CannotSignInError(f"give the {', the '.join([*lacks, *again])}")
    if again:
        raise CannotSignInError(f"a new address needs the {listed(again)} again")


def _write_settings(tx: Transaction, saving: _Saving) -> dict[str, Changed]:
    """Writes the choice's plain values in `tx`, the address and the kind first; gives what changed, by field.

    Each that differs from what an operator set, or that none set, even where the code gives the same.
    """
    side, held, choice = saving.side, saving.held, saving.side.choice
    settings = saving.settings()
    plain = [name for name in saving.typed if not side.is_secret(name)]
    changed: dict[str, Changed] = {}
    for name in sorted(plain, key=lambda name: (name != choice.base_url, name != choice.kind, name)):
        target, value = Target(side.connection, side.stored(name)), settings[name]
        if value and (name not in held.set_by_operator or value != held.settings[name]):
            changed[name] = write_setting(tx, saving.connection, target, value)
        elif not value and (erased := erase_setting(tx, target)) is not None:
            changed[name] = erased
    return changed


def _write(
    tx: Transaction, saving: _Saving, context: Context, key: EncryptionKey | None, *, allow_http: bool
) -> Changed:
    """Makes each change of the choice in `tx`: its settings, then what they leave behind removed, then the secrets typed."""
    side, held, kind = saving.side, saving.held, saving.side.choice.kind
    changed = _write_settings(tx, saving)
    if changed:
        HeldChoice(side, kind, saving.row, held).setting_edited(tx, allow_http=allow_http)
    for name in sorted(name for name, value in saving.typed.items() if value and side.is_secret(name)):
        target = Target(side.connection, side.stored(name))
        set_secret_in(tx, target, saving.typed[name], tenant_id=context.tenant_id, key=key)
    stored = side.stored(kind)
    return changed.get(kind, Changed(side.connection, stored, held.versions.get(stored, 0)))


def choose_sign_in(
    store: Store, caller: Caller, chosen: SideChoice, *, key: EncryptionKey | None, allow_http: bool
) -> Changed:
    """Saves how a side signs in, for a caller who may change connections; gives the kind's setting and its version now.

    `key` seals the secrets; `allow_http` is the development setting (FCON_SIGN_IN_ALLOW_HTTP).
    Raises `NotAllowedError`, or a `ConnectionRefusedError` once audited, nothing then saved.
    """
    context = caller.context

    def work(tx: Transaction) -> Changed:
        """Every change of the choice, once all of it is checked, its reason last."""
        saving = _saving(tx, chosen)
        _refuse_incomplete(saving, allow_http=allow_http)
        if not (context.reason or "").strip():
            raise CannotSignInError("every change to a connection needs a reason")
        check_reason(context)
        return _write(tx, saving, context, key, allow_http=allow_http)

    return run_change(store, caller, Target(chosen.connection, side_name(chosen.side, "sign_in")), SET, work)
