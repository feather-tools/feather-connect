"""JSON with exact numbers, for connector authors (ADR 0067): promised stable between versions.

`exact_json` spells a value as JSON with its decimals exactly as they are, and `read_exact_json`
reads such a text back with each number as a `Decimal` or an `int`, so a price is never rounded on
its way to another system. The code lives in the shared core, which may change: import them from here.
"""

from fcon_sdk.core.exact_json import exact_json, read_exact_json

__all__ = ["exact_json", "read_exact_json"]
