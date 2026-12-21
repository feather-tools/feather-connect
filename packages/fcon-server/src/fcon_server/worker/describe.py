"""Prints a package's definitions as JSON: run as `python -I -m fcon_server.worker.describe <module> <package> <version> <limits>`.

The worker runs it in a process of its own, with a host's environment and the package's folders
in its `PYTHONPATH` (`fcon_server.worker.load_check`), so the package's code is imported where no
database address or secret is. Like a host, it first locks itself down with the limits it is
given, then puts those folders on its path (host-isolation, decision 3). The definitions are those
`fcon build` writes for the catalog. They go to a duplicate of standard output kept apart before the
package's code is imported, standard output itself then pointing at standard error, so what that
code prints never spoils them.
"""

import json
import os
import sys
from collections.abc import Sequence
from typing import TextIO

from fcon_sdk import import_declarations
from fcon_sdk.boundary.lockdown import limits_of, lock_down, package_path
from fcon_sdk.catalog import catalog_definitions


def main(argv: Sequence[str], answer: TextIO | None = None) -> None:
    """Prints the definitions of the package whose code is the module `argv[0]`, named `argv[1]` at version `argv[2]`.

    Printed to `answer`, or to standard output when it is None.
    """
    module, package, version = argv
    definitions = catalog_definitions(import_declarations(module), package=package, version=version)
    print(json.dumps(definitions), file=answer)


def _answer_apart() -> TextIO:
    """A stream on a duplicate of standard output, for the answer; standard output, its descriptor and `sys.stdout`, then goes to standard error."""
    sys.stdout.flush()
    answer = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")  # not inherited by a child (PEP 446)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    return answer


def run(argv: Sequence[str]) -> None:
    """The process's work: keeps the answer apart, locks down with the limits after the first three of `argv`, puts the package on its path, then `main`."""
    module, package, version, *limits = argv
    with _answer_apart() as answer:
        lock_down(limits_of(limits))
        sys.path[0:0] = package_path(os.environ)
        main([module, package, version], answer)


if __name__ == "__main__":  # pragma: no cover - run with a host's environment, which coverage's settings never reach
    run(sys.argv[1:])
