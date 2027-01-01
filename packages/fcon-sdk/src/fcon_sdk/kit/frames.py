"""The limits of what crosses to the hub, for connector authors (ADR 0067): promised stable between versions.

`DELETED_KEYS_CAP` is how many bytes of keys one block may say are deleted, as JSON spells them: a
source that finds more yields them over several blocks. The code lives in the package host's own
module, which may change: import it from here.
"""

from fcon_sdk.boundary.frames import DELETED_KEYS_CAP

__all__ = ["DELETED_KEYS_CAP"]
