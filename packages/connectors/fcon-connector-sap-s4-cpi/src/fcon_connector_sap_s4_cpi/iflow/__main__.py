"""Builds the iFlow archive: `python -m fcon_connector_sap_s4_cpi.iflow <out.zip>` (design decision 7)."""

import argparse
import sys
from pathlib import Path

from fcon_connector_sap_s4_cpi.iflow import build


def main() -> int:
    """Writes the archive where the command line says, and says where; 0 when it was written."""
    parser = argparse.ArgumentParser(
        prog="python -m fcon_connector_sap_s4_cpi.iflow",
        description="Builds the iFlow archive to import into SAP Integration Suite.",
    )
    parser.add_argument("out", type=Path, help="where to write the archive, such as fcon-iflow.zip")
    out: Path = parser.parse_args().out
    build(out)
    print(f"wrote the iFlow archive {out}")
    return 0


sys.exit(main())  # run only as `python -m`: nothing imports this module
