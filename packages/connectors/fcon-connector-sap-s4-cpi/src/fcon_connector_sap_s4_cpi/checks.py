"""The package's self-check: the iFlow's version and allow-list against the package's, then each API's metadata (design 8).

`check_side` is the package's `check`, run by the kit once for each set side. It tells the side
by the name the package host gives its logger (`fcon.flow.read-side`, `fcon.flow.write-side`)
and asks that entry point's `_info`, the iFlow's account of itself. It fails when the iFlow's
major version differs from the one the package needs, or is older, and names each of the
package's calls for that entry point the iFlow's allow-list lacks. On the read side it then reads
each API's `$metadata`, which changes nothing; a refusal fails as a read's does, and a document
that lacks an entity set, navigation or property a stream reads (its `READS`) fails naming each:
an API's release may lack one, such as the prices' day count (design decision 3c). A plain search
for `Name="<name>"` is enough; SAP's document is never parsed. The streams are tried by the kit
(their first block). Raises `Fail` with why, which the test's line shows.
"""

import re
from typing import cast

from fcon_connector_sap_s4_cpi import prices, products
from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST, INFO, EntryPoint
from fcon_connector_sap_s4_cpi.odata import ODataClient
from fcon_sdk.changes import Fail
from fcon_sdk.connectors import Context

METADATA = "/$metadata"
REIMPORT = "import the archive of this package version"
UNREADABLE = f"the iFlow's account of itself is not one this package can read: {REIMPORT}"
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
READS = {products.API: products.READS, prices.API: prices.READS}  # what each API must name


def check_side(ctx: Context) -> None:
    """Checks the side's entry point of the iFlow; raises `Fail` with why it is not the one the package needs."""
    entry_point: EntryPoint = "write" if ctx.log.name.endswith("write-side") else "read"
    client = ODataClient(ctx, f"reading the iFlow's {entry_point} entry point", entry_point)
    ctx.log.info("checking the iFlow's %s entry point, correlation id %s", entry_point, client.correlation_id)
    version, allow_list = _account(client.json(client.get(INFO)))
    if version[0] != _version(ALLOW_LIST.iflow_version)[0] or version < _version(ALLOW_LIST.iflow_version):
        given = ".".join(str(part) for part in version)
        raise Fail(f"the iFlow is version {given} and the package needs {ALLOW_LIST.iflow_version}: {REIMPORT}")
    calls = ALLOW_LIST.read if entry_point == "read" else ALLOW_LIST.write
    if missing := [call for call in calls if call not in allow_list]:
        raise Fail(f"the iFlow's {entry_point} allow-list lacks {', '.join(missing)}: {REIMPORT}")
    for call in calls:
        if call.endswith(METADATA):
            path = call.split(" ", 1)[1]
            service = path.removesuffix(METADATA).rsplit("/", 1)[-1]
            answer = client.get(path, accept="application/xml", what=f"reading what {service} holds")
            text = answer.body.decode("utf-8", errors="replace")
            if missing := [name for name in READS.get(service, ()) if f'Name="{name}"' not in text]:
                raise Fail(f"SAP's {service} lacks {', '.join(missing)}, which this package reads")


def _account(given: object) -> tuple[tuple[int, ...], list[str]]:
    """The version and allow-list of the iFlow's account of itself; raises `Fail` for one the package cannot read."""
    account = cast(dict[str, object], given) if isinstance(given, dict) else {}
    version, allow_list = account.get("version"), account.get("allow_list")
    if not isinstance(version, str) or not _VERSION.fullmatch(version) or not isinstance(allow_list, list):
        raise Fail(UNREADABLE)
    return _version(version), [str(call) for call in cast(list[object], allow_list)]


def _version(spelled: str) -> tuple[int, ...]:
    """A version's three numbers, MAJOR.MINOR.PATCH."""
    return tuple(int(part) for part in spelled.split("."))
