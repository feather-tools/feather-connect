"""The iFlow archive the customer imports into SAP Integration Suite, built from the package's source (design 7).

`source/` holds the iFlow project "fcon" as CPI exports it, unzipped: its manifest, the BPMN2
flow with its two entry points, the definitions of its externalized parameters, and the Groovy
script that checks each call against its entry point's allow-list. `build` writes them into one
zip, adding `parameters.prop`: each entry point's allow-list and the iFlow's version, from the
package's `allow_list.toml`, so the iFlow lets through exactly the calls the package makes, and
the defaults of what the customer sets when configuring it in CPI. The zip is the same for the
same source: its entries are sorted and dated alike. `python -m fcon_connector_sap_s4_cpi.iflow
<out.zip>` runs it.
"""

import zipfile
from collections.abc import Iterator
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST

PARAMETERS = "src/main/resources/parameters.prop"
# What the customer sets when configuring the iFlow in CPI, as it starts out (README, the CPI setup).
CONFIGURED = {
    "S4_VIRTUAL_HOST": "s4hana",
    "S4_VIRTUAL_PORT": "443",
    "CLOUD_CONNECTOR_LOCATION_ID": "",
    "S4_CREDENTIAL": "FCON_S4_READ",  # the read entry point's SAP user: display only
    "S4_WRITE_CREDENTIAL": "FCON_S4_WRITE",  # the write entry point's: create and display the documents posted
    "SAP_CLIENT": "100",
}
DATED = (1980, 1, 1, 0, 0, 0)  # every entry's date, so the same source makes the same zip


def parameters() -> str:
    """The iFlow's `parameters.prop`: its version and each entry point's calls, separated by `;`, then the configured."""
    values = {
        "IFLOW_VERSION": ALLOW_LIST.iflow_version,
        "READ_ALLOW_LIST": ";".join(ALLOW_LIST.read),
        "WRITE_ALLOW_LIST": ";".join(ALLOW_LIST.write),
        **CONFIGURED,
    }
    return "#Store parameters\n" + "".join(f"{name}={value}\n" for name, value in values.items())


def build(out: Path) -> None:
    """Writes the iFlow archive to `out`: the source's files, then `parameters.prop`."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(_files(files(__name__) / "source", "")):
            _write(archive, name, data)
        _write(archive, PARAMETERS, parameters().encode("iso-8859-1"))


def _files(folder: Traversable, prefix: str) -> Iterator[tuple[str, bytes]]:
    """Each file under `folder`, by its path in the archive, and its bytes."""
    for each in folder.iterdir():
        if each.is_dir():
            yield from _files(each, f"{prefix}{each.name}/")
        else:
            yield f"{prefix}{each.name}", each.read_bytes()


def _write(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    """Adds one file to the archive, dated `DATED`."""
    archive.writestr(zipfile.ZipInfo(name, DATED), data, zipfile.ZIP_DEFLATED)
