"""Starts a package host: `python -I -m fcon_sdk.boundary <limits>` (`fcon_sdk.boundary.host`).

It locks itself down first (`lockdown`), then puts the package's folders, from `PYTHONPATH`, on its
path: started with `-I`, nothing in them is imported before (host-isolation, decision 3). It watches
its worker from the start, and ends as soon as the worker does (`parent_watch`).
"""

import os
import sys

from fcon_sdk.boundary.lockdown import limits_of, lock_down, package_path
from fcon_sdk.boundary.parent_watch import watch_parent

watch_parent()
lock_down(limits_of(sys.argv[1:]))
sys.path[0:0] = package_path(os.environ)

from fcon_sdk.boundary.host import main  # only once locked down

main()
