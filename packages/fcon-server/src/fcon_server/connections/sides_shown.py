"""Each side of a connection whose operator chooses how it signs in, as shown (spec: sign-in-choice; ADR 0057).

`shown_sides` puts together, for the pages and `fcon connections show`, what a side holds of the
fields its connection's choice names: the kind chosen, each field's value or whether its secret
is set, who changed it and when, its version, what the kind still lacks, and, for a side that
signs in with OAuth2, where its sign-in stands. `side_words` says it in one line. Works from what
`viewing` read; reads nothing itself, and never holds a secret's value.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from fcon_sdk.kit.sign_in import OAuth2
from fcon_server.connections.named import SIDES, NamedConnection
from fcon_server.connections.shown_values import ShownSecret, ShownSetting
from fcon_server.connections.sign_in_choices import (
    ChoiceSide,
    FieldValues,
    Unmet,
    choice_side,
    option_of,
    unmet,
    unmet_words,
)
from fcon_server.connections.sign_in_shown import ShownSignIn, sign_in_words

NOT_CHOSEN = "not chosen yet"


@dataclass(frozen=True)
class ShownSide:
    """A side as shown: the choice it offers, its users, its fields by the connection's names, and its OAuth2 sign-in's state.

    `values` are its settings in force, by field, one the code gives nothing None. `token` is where
    its shared token stands, read for the connection's own page only.
    """

    offered: ChoiceSide
    users: tuple[str, ...]
    values: FieldValues
    settings: Mapping[str, ShownSetting] = field(repr=False)
    secrets: Mapping[str, ShownSecret] = field(repr=False)
    token: ShownSignIn | None = None

    @property
    def side(self) -> str:
        """The side: read or write."""
        return self.offered.side

    @property
    def option(self) -> str | None:
        """The kind in force; None while none is chosen."""
        return option_of(self.offered.choice, self.values)

    @property
    def unmet(self) -> tuple[Unmet, ...]:
        """What the side can't sign in without yet, by the rule the worker uses; none when it is ready."""
        saved_for = {name: each.addresses_fingerprint for name, each in self.secrets.items() if each.is_set}
        return unmet(self.offered, self.values, saved_for)

    @property
    def sign_in(self) -> ShownSignIn | None:
        """Where the sign-in of a side that signs in with OAuth2 stands; None for any other kind, or one that lacks a value."""
        is_oauth2 = isinstance(self.offered.choice.in_force(self.values), OAuth2)
        return self.token if is_oauth2 and not self.unmet else None

    def _needed(self) -> list[str]:
        """The fields the side needs: the kind itself, and what the chosen one needs."""
        choice = self.offered.choice
        return [choice.kind, *(() if self.option is None else choice.needed(self.option))]

    def needed_settings(self) -> list[bool]:
        """For each setting the side needs, whether it has one it can use."""
        unmet = {each.name for each in self.unmet}
        return [name not in unmet for name in self._needed() if name in self.settings]

    def needed_secrets(self) -> list[bool]:
        """For each secret the side needs, whether it has one it can use."""
        unmet = {each.name for each in self.unmet}
        return [name not in unmet for name in self._needed() if name in self.secrets]


def shown_sides(
    named: NamedConnection, settings: Sequence[ShownSetting], secrets: Sequence[ShownSecret]
) -> tuple[ShownSide, ...]:
    """Both sides of the connection `named`, of its `settings` and `secrets` as shown; none when its operator chooses no sign-in."""
    by_setting = {each.setting: each for each in settings}
    by_secret = {each.secret: each for each in secrets}
    found: list[ShownSide] = []
    for side in SIDES:
        offered = None if named.sign_in is None else choice_side(named.sign_in, side)
        if offered is None:
            continue
        plain = {name: by_setting[offered.stored(name)] for name in offered.fields() if not offered.is_secret(name)}
        kept = {name: by_secret[offered.stored(name)] for name in offered.fields() if offered.is_secret(name)}
        # A default of None is shown as the text "none"; here it is no value.
        values = {name: each.value if each.changed_at else offered.default(name) for name, each in plain.items()}
        found.append(ShownSide(offered, named.side_users.get(side, ()), values, plain, kept))
    return tuple(found)


def set_by_name(shown: ShownSide, names_of: Callable[[Collection[str]], Mapping[str, str]]) -> ShownSide:
    """The side with who set each secret last as a person reads it, by the names `names_of` gives actors."""
    names = names_of({each.changed_by for each in shown.secrets.values() if each.changed_by is not None})
    secrets = {
        name: each if each.changed_by is None else replace(each, changed_by=names[each.changed_by])
        for name, each in shown.secrets.items()
    }
    return replace(shown, secrets=secrets)


def side_words(shown: ShownSide, at: Callable[[datetime], str]) -> str:
    """Where the side's sign-in stands in one line, a time spelled by `at`: "ready", "the API key isn't set", "signed in until <time>"."""
    if shown.option is None:
        return NOT_CHOSEN
    if shown.unmet:
        return unmet_words(shown.unmet)
    return "ready" if shown.sign_in is None else sign_in_words(shown.sign_in, at)
