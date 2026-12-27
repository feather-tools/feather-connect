"""The write side's client from the read side's: the one rule (write-side-read-client design decisions 1 and 2; issue 218).

A package whose `OAuth2` declares `write_uses_read_client` has its write side sign in with the
read side's client id and client secret while the operator has not set the write side's own. The
worker's snapshot (`sign_in_values`) and the connection's page (`viewing`) both ask here:

- a plain part (a client id) the write side has no value for, the code giving none, is the read side's;
- a secret part (a client secret) the write side has no row for is the read side's only while the
  read side's was saved for the write side's token and base addresses in force (C1): never sent
  to an address it was not entered for.

Plain functions of values; never reads the store, never sees a secret's value.
"""

from fcon_sdk.kit.sign_in import OAuth2

CLIENT_PARTS = ("client_id", "client_secret")  # the parts of the client, which the write side may take


def takes_read_client(side: str, declaration: OAuth2) -> bool:
    """Whether the `side` of a connection signing in by `declaration` takes the read side's client where it has none."""
    return side == "write" and declaration.write_uses_read_client


def takes_read_setting(*, own_is_set: bool, has_default: bool) -> bool:
    """Whether a plain client part is the read side's: the write side has no value of its own, and the code gives none."""
    return not own_is_set and not has_default


def takes_read_secret(*, own_is_set: bool, read_saved_for: str | None, write_addresses: str) -> bool:
    """Whether a secret client part is the read side's: the write side has none, the read side's saved for its addresses.

    `read_saved_for` is the fingerprint of the addresses the read side's secret was saved for, None
    when it is not set or was saved before addresses were kept; `write_addresses` the fingerprint of
    the write side's addresses in force.
    """
    return not own_is_set and read_saved_for is not None and read_saved_for == write_addresses
