"""Saving how a side signs in, whole or not at all: the page's one Save (http-connector design decision 3; ADR 0057).

`choose_sign_in` takes a side's kind, address, values and the versions the page read, and saves
them in one transaction under the side's lock, each changed value with its own version and audit
record and the one reason, through the same changes the command line makes one at a time
(`changing`). A refusal rolls everything back and is audited, naming what to give:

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
    clear_in,
    named_in,
    run_change,
    set_in,
    set_secret_in,
)
from fcon_server.connections.named import side_name
from fcon_server.connections.refusals import CannotSignInError, ChangedSinceReadError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_choices import (
    GIVE_THE_ADDRESS,
    ChoiceSide,
    ChoiceValues,
    FieldValues,
    addresses_for,
    choice_side,
    option_of,
    problem_with,
    read_choice,
)
from fcon_server.connections.sign_in_edits import lock_side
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
    """A Save under way, checked against what the side holds: `typed` is by the connection's field, the chosen kind's alone."""

    side: ChoiceSide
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
    lock_side(tx, side.connection, side.side)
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
    return _Saving(side, chosen, held, {**typed, choice.kind: chosen.option, choice.base_url: chosen.base_url})


def _refuse_incomplete(saving: _Saving, *, allow_http: bool) -> None:
    """Raises `CannotSignInError` for a choice the side can't sign in with: what to give, or why it can't be used."""
    side, held, settings = saving.side, saving.held, saving.settings()
    if not settings[side.choice.base_url]:
        raise CannotSignInError(GIVE_THE_ADDRESS)
    if (problem := problem_with(side.choice, settings, allow_http=allow_http)) is not None:
        raise CannotSignInError(problem)
    is_same_kind = option_of(side.choice, held.settings) == saving.chosen.option
    lacks: list[str] = []
    again: list[str] = []
    for name, words in side.choice.needed(saving.chosen.option).items():
        if saving.typed[name] or settings.get(name):
            continue
        kept = held.secrets.get(name) if is_same_kind else None
        if kept is None:
            lacks.append(words)
        elif kept.addresses_fingerprint != addresses_for(side, settings, name):
            again.append(words)
    if lacks:
        raise CannotSignInError(f"give the {', the '.join([*lacks, *again])}")
    if again:
        raise CannotSignInError(f"a new address needs the {listed(again)} again")


def _write(tx: Transaction, saving: _Saving, context: Context, key: EncryptionKey | None) -> Changed:
    """Makes each change of the choice in `tx`: the address, the kind and the settings that differ, then the secrets typed.

    The settings were checked together, so none is refused half way for one still to be written.
    """
    side, held, choice = saving.side, saving.held, saving.side.choice
    kind = Changed(side.connection, side.stored(choice.kind), held.versions.get(side.stored(choice.kind), 0))
    order = sorted(saving.typed, key=lambda name: (name != choice.base_url, name != choice.kind, name))
    settings: FieldValues = saving.settings()
    for name in [each for each in order if not side.is_secret(each) and settings[each] != held.settings[each]]:
        target = Target(side.connection, side.stored(name))
        if saving.typed[name]:
            changed = set_in(tx, target, saving.typed[name], allow_http=True)
        else:
            changed = clear_in(tx, target, allow_http=True)
        kind = changed if name == choice.kind else kind
    for name in [each for each in order if side.is_secret(each) and saving.typed[each]]:
        target = Target(side.connection, side.stored(name))
        set_secret_in(tx, target, saving.typed[name], tenant_id=context.tenant_id, key=key)
    return kind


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
        return _write(tx, saving, context, key)

    return run_change(store, caller, Target(chosen.connection, side_name(chosen.side, "sign_in")), SET, work)
