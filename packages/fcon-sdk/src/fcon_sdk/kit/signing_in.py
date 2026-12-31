"""Signing in, for connector authors (ADR 0067): promised stable between versions.

`SignInFail` is the lasting error of a side whose key, or user and password, can't be sent or was
refused: it fails the whole task, never one batch of it. A connector raises it, or lets it pass. The code lives in
the package host's own module, which may change: import it from here.
"""

from fcon_sdk.boundary.signing_in import SignInFail

__all__ = ["SignInFail"]
