"""How a connection's page and `fcon connections show` show the write side's client taken from the read side's (issue 218).

write-side-read-client design decisions 1 and 2. `viewing` hands `with_read_client` the settings
and secrets it read for a connection that signs in with the one OAuth2 its package declares;
where the package lets the write side take the read side's client (`read_client`, the rule the
worker's snapshot follows too), the write side's unset client id shows the read side's, source
"read side", and its own may be cleared back to it; its unset client secret shows as the read
side's while that was saved for the write side's addresses in force, else as the read side's
being for other addresses; its own client secret may be cleared. `is_same_client` says both
sides' client ids in force are one, for any such package. Reads only what `viewing` read: never
a secret's sealed bytes.
"""

from collections.abc import Mapping
from dataclasses import replace

from fcon_server.connections.read_client import CLIENT_PARTS, takes_read_client, takes_read_secret, takes_read_setting
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.sign_in_values import SideSignIn, addresses_fingerprint, code_default, stored_names

type Shown = tuple[tuple[ShownSetting, ...], tuple[ShownSecret, ...]]


def _in_force(side: SideSignIn, part: str, settings: Mapping[str, ShownSetting]) -> str | None:
    """A plain part's value in force on `side`, as the worker signs in with it: the operator's, the read side's, else the code's."""
    shown = settings.get(stored_names(side)[part][0])
    if shown is not None and shown.source in (Source.OPERATOR, Source.READ_SIDE):
        return shown.value
    return code_default(side, part)


def addresses_shown(side: SideSignIn, settings: Mapping[str, ShownSetting]) -> str:
    """The fingerprint of the side's token and base addresses in force, made from its settings as shown."""
    return addresses_fingerprint(*(_in_force(side, part, settings) or "" for part in ("token_url", "base_url")))


def _client_id(side: SideSignIn, own: ShownSetting, read: ShownSetting | None) -> ShownSetting:
    """The write side's client id as shown: the read side's where it takes it; its own offering Clear back to the read side's."""
    has_default = code_default(side, "client_id") is not None
    is_own = own.source is Source.OPERATOR
    if not takes_read_setting(own_is_set=is_own, has_default=has_default):
        return replace(own, has_default=True) if is_own and not has_default else own
    if read is None or read.source is not Source.OPERATOR:
        return own
    return ShownSetting(own.setting, read.value, Source.READ_SIDE, None, None, own.version)


def _client_secret(part: str, own: ShownSecret, read: ShownSecret | None, addresses: str) -> ShownSecret:
    """The write side's client secret as shown: its own, which may be cleared; else the read side's, or why not."""
    if own.is_set:
        return replace(own, can_clear=part == "client_secret")
    read_saved_for = None if read is None or not read.is_set else read.addresses_fingerprint
    if takes_read_secret(own_is_set=False, read_saved_for=read_saved_for, write_addresses=addresses):
        return replace(own, from_read_side=True)
    return replace(own, read_side_elsewhere=read is not None and read.is_set)


def with_read_client(write: SideSignIn, settings: tuple[ShownSetting, ...], secrets: tuple[ShownSecret, ...]) -> Shown:
    """The connection's settings and secrets, the write side's client parts shown as `read_client` takes them; else as given."""
    if not takes_read_client(write.side, write.declaration):
        return settings, secrets
    own, read = stored_names(write), stored_names(replace(write, side="read"))
    by_setting = {each.setting: each for each in settings}
    by_secret = {each.secret: each for each in secrets}
    addresses = addresses_shown(write, by_setting)
    shown_settings: dict[str, ShownSetting] = {}
    shown_secrets: dict[str, ShownSecret] = {}
    for part in (each for each in CLIENT_PARTS if each in own):
        name, is_secret = own[part]
        if is_secret:
            shown_secrets[name] = _client_secret(part, by_secret[name], by_secret.get(read[part][0]), addresses)
        else:
            shown_settings[name] = _client_id(write, by_setting[name], by_setting.get(read[part][0]))
    return (
        tuple(shown_settings.get(each.setting, each) for each in settings),
        tuple(shown_secrets.get(each.secret, each) for each in secrets),
    )


def is_same_client(write: SideSignIn, settings: tuple[ShownSetting, ...]) -> bool:
    """Whether both sides' client ids in force, as shown, are one and the same, not empty; False for a client id kept as a secret."""
    if stored_names(write)["client_id"][1]:
        return False
    by_setting = {each.setting: each for each in settings}
    write_id = _in_force(write, "client_id", by_setting)
    return bool(write_id) and write_id == _in_force(replace(write, side="read"), "client_id", by_setting)
