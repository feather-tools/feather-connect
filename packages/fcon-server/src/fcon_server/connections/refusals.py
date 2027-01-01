"""Why a change to a connection is refused (connection-secrets decisions 2 to 5 and 9; oauth2-tokens decision 9).

Each refusal says what is wrong and what to do, naming the connection and the setting or secret,
never a secret's value. `ConnectionRefusedError` is their common base: the changes audit and log
each one, and the command line prints it through the error helper. A test that cannot run
(`NotUsedByPackageError`, `NoTestError`) changes nothing, so it is not audited.
"""

from collections.abc import Iterable

from fcon_server.api.environment import LONGEST_REASON


class ConnectionRefusedError(Exception):
    """A change to a connection that is refused for a rule: nothing is written but its audit record."""


class NeedsAReasonError(ConnectionRefusedError):
    """The change gave no reason, or one longer than `LONGEST_REASON` characters (decision 4)."""

    def __init__(self, *, too_long: bool = False) -> None:
        super().__init__(
            f"a reason is at most {LONGEST_REASON} characters: give a shorter one"
            if too_long
            else "every change to a connection needs a reason: give one"
        )


class NoSuchConnectionError(ConnectionRefusedError):
    """No connector in the code names the connection, and nothing is stored for it."""

    def __init__(self, connection: str) -> None:
        super().__init__(f"no connector in the code names the connection {connection}: see the list of connections")


def _names(names: Iterable[str]) -> str:
    """The names in order, joined by commas, or "none"."""
    return ", ".join(sorted(names)) or "none"


class UnknownSettingError(ConnectionRefusedError):
    """The connection has no setting by that name."""

    def __init__(self, connection: str, setting: str, known: Iterable[str]) -> None:
        super().__init__(f"{connection} has no setting {setting}; its settings are {_names(known)}")


class IsASecretError(ConnectionRefusedError):
    """A secret was named as a setting: its value is set only through set-secret, never shown."""

    def __init__(self, connection: str, secret: str) -> None:
        super().__init__(f"{secret} is a secret of {connection}: set it with set-secret, which never shows it")


class BadValueError(ConnectionRefusedError):
    """The value is not of the setting's kind; `why` is the SDK's words, saying what is expected."""

    def __init__(self, connection: str, why: str) -> None:
        super().__init__(f"{connection}: {why}")


class UnknownSecretError(ConnectionRefusedError):
    """The connection has no secret by the name given; the name is not repeated, as it may be a mistyped value."""

    def __init__(self, connection: str, known: Iterable[str]) -> None:
        super().__init__(f"{connection} has no secret by that name; its secrets are {_names(known)}")


class SecretTooShortError(ConnectionRefusedError):
    """A secret shorter than the masker's shortest would show in logs (decision 9)."""

    def __init__(self, shortest: int) -> None:
        super().__init__(f"a secret is at least {shortest} characters, or a log could show it: give the whole value")


class NoEncryptionKeyError(ConnectionRefusedError):
    """The server has no key to seal secrets with (decision 3)."""

    def __init__(self) -> None:
        super().__init__("the server has no key for secrets: give the server FCON_ENCRYPTION_KEY, a Fernet key, first")


class ChangedSinceReadError(ConnectionRefusedError):
    """The value is no longer at the version the change read (decision 5, convention 13)."""

    def __init__(self, connection: str, name: str) -> None:
        super().__init__(
            f"the {name} of {connection} was changed by someone else since it was read: show it again, then retry"
        )


class AddressesChangedError(ChangedSinceReadError):
    """The side's token or base address is no longer the one a sign-in secret was entered for (issue 159).

    A kind of `ChangedSinceReadError`, so it is answered, audited and logged as one.
    """

    def __init__(self, connection: str, side: str) -> None:
        ConnectionRefusedError.__init__(
            self,
            f"the addresses of {connection}'s {side} side were changed by someone else since you opened this form. "
            "Nothing was saved. Check the addresses, then enter the secret again",
        )


class RefreshTokenInUseError(ConnectionRefusedError):
    """The refresh token is the one another side already signs in with (oauth2-tokens, B3): its value is never named.

    The side is named when known; one whose edit committed in the same moment is "another side".
    """

    def __init__(self, side: str | None = None, connection: str | None = None) -> None:
        used_by = "another side" if side is None or connection is None else f"the {side} side of {connection}"
        super().__init__(f"that refresh token is already used by {used_by}: give each side a refresh token of its own")


class SecretNotClearableError(ConnectionRefusedError):
    """A secret that clearing would leave with no value at all: only the write side's client secret, whose package lets the write side take the read side's, is cleared (issue 218)."""

    def __init__(self) -> None:
        super().__init__("only the write side's client secret can be cleared: the write side then uses the read side's")


class CannotSignInError(ConnectionRefusedError):
    """What was given a side whose operator chooses its sign-in is one it can't sign in with; `why` says what to give (ADR 0057)."""

    def __init__(self, why: str) -> None:
        super().__init__(why)


class NotUsedByPackageError(ConnectionRefusedError):
    """No dataset or route of the package version tested uses the connection (decision 6)."""

    def __init__(self, connection: str, package: str, version: str) -> None:
        super().__init__(
            f"no dataset or route of {package} {version} uses {connection}: give the folder of a package that does"
        )


class NoTestError(ConnectionRefusedError):
    """No connector of the package that uses the connection has a `test` (decision 6)."""

    def __init__(self, connection: str) -> None:
        super().__init__(
            f"no connector of the package that uses {connection} has a test: give its source or destination a test method"
        )
