"""Prints a package's definitions as JSON: run as `python -I -m fcon_server.worker.describe <module> <package> <version> <limits>`.

The worker runs it in a process of its own, with a host's environment and the package's folders
in its `PYTHONPATH` (`fcon_server.worker.load_check`), so the package's code is imported where no
database address or secret is. Like a host, it first locks itself down with the limits it is
given, then puts those folders on its path (host-isolation, decision 3). The definitions are those
`fcon build` writes for the catalog.
"""

import json
import os
import sys
from collections.abc import Sequence

from fcon_sdk import import_declarations
from fcon_sdk.boundary.lockdown import limits_of, lock_down, package_path
from fcon_sdk.catalog import catalog_definitions


def main(argv: Sequence[str]) -> None:
    """Prints the definitions of the package whose code is the module `argv[0]`, named `argv[1]` at version `argv[2]`."""
    module, package, version = argv
    definitions = catalog_definitions(import_declarations(module), package=package, version=version)
    print(json.dumps(definitions))


def run(argv: Sequence[str]) -> None:
    """The process's work: locks down with the limits after the first three of `argv`, puts the package on its path, then `main`."""
    module, package, version, *limits = argv
    lock_down(limits_of(limits))
    sys.path[0:0] = package_path(os.environ)
    main([module, package, version])


if __name__ == "__main__":  # pragma: no cover - run with a host's environment, which coverage's settings never reach
    run(sys.argv[1:])
