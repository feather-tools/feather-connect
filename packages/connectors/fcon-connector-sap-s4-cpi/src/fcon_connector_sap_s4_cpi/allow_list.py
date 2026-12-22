"""The package's allow-list: the calls each entry point of the iFlow lets through, and the iFlow version needed (design 4).

`ALLOW_LIST` is read once from `allow_list.toml`, shipped with the package. A call is on an entry
point's list when its method is an entry's and its path, before any `?`, is the entry's path, or
that path followed by one key in parentheses (`A_Product('FG-1001')`). The iFlow's own `_info`
is on every list. The OData client refuses a call off the list before sending it; the iFlow build
writes the same lists into the iFlow's parameters, so CPI refuses it too.
"""

import re
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal, cast

type EntryPoint = Literal["read", "write"]

INFO = "_info"  # the iFlow's account of itself, answered by the iFlow on each entry point
# One key in parentheses: quoted texts (a quote in one doubled) and other characters, but no
# parenthesis, slash or stray quote, so nothing can follow the key.
_KEY = r"\((?:'(?:[^']|'')*'|[^'()/])*\)"


@dataclass(frozen=True)
class AllowList:
    """Each entry point's calls, as "<METHOD> <path>", and the iFlow version the package needs (MAJOR.MINOR.PATCH)."""

    iflow_version: str
    read: tuple[str, ...]
    write: tuple[str, ...]

    def allows(self, entry_point: EntryPoint, method: str, path: str) -> bool:
        """Whether the entry point's list lets `method` on `path` (a path under the entry point) through."""
        path = path.split("?", 1)[0]
        if path == INFO:
            return True
        for call in self.read if entry_point == "read" else self.write:
            allowed_method, allowed_path = call.split(" ", 1)
            if method == allowed_method and re.fullmatch(re.escape(allowed_path) + f"(?:{_KEY})?", path):
                return True
        return False


def _read() -> AllowList:
    """The allow-list shipped with the package."""
    spelled = tomllib.loads(files("fcon_connector_sap_s4_cpi").joinpath("allow_list.toml").read_text(encoding="utf-8"))
    return AllowList(
        iflow_version=cast(str, spelled["iflow_version"]),
        read=tuple(cast(list[str], spelled["read"]["calls"])),
        write=tuple(cast(list[str], spelled["write"]["calls"])),
    )


ALLOW_LIST = _read()
