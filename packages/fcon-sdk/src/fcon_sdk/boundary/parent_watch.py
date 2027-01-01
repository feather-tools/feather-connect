"""A package host ends as soon as the worker that started it does, however the worker ended (#255, #202 group 1 B).

A worker killed alone, as when its machine runs out of memory, would otherwise leave its host sending
the rest of a block that another worker now sends. A thread of the host's own watches the worker: on
Windows it waits on the handle of the worker its environment names (`FCON_WORKER_PID`: its parent may
be a virtual environment's launcher), which is signalled the moment it ends; elsewhere it looks every
`LOOK_EVERY_S` whether its parent has changed, as it does once the worker is gone. Then
the host ends at once, writing nothing more. Not the kernel's parent-death signal: it fires when the
worker's thread that started the host ends, which a worker's threads do.
"""

import ctypes
import os
import sys
import threading
import time

LOOK_EVERY_S = 0.2
_SYNCHRONIZE = 0x00100000  # the right to wait on a Windows process
_INFINITE = 0xFFFFFFFF
ORPHANED = 70  # the host's exit code once its worker has gone


def watch_parent() -> None:
    """Starts the thread that ends this process once its parent, the worker, has ended; before any package code runs."""
    watch = _WATCHES.get(sys.platform, _looked_at)
    named = os.environ.pop("FCON_WORKER_PID", None)  # taken out: package code sees no FCON_ variable
    parent = int(named) if named and watch is not _looked_at else os.getppid()
    threading.Thread(target=watch, args=(parent,), name="fcon-parent-watch", daemon=True).start()


def _waited_on(parent: int) -> None:  # pragma: no cover - Windows only; the hosting tests prove it there
    """Waits for the Windows process `parent` to end, then ends this one; at once if it can't be opened, as gone."""
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, parent)
        if handle:
            kernel32.WaitForSingleObject(handle, _INFINITE)
    os._exit(ORPHANED)


def _looked_at(parent: int) -> None:
    """Looks every `LOOK_EVERY_S` whether this process's parent is still `parent`, and ends it once it is not."""
    while os.getppid() == parent:
        time.sleep(LOOK_EVERY_S)
    os._exit(ORPHANED)


_WATCHES = {"win32": _waited_on}  # how each system's host watches its worker; any other looks at its parent
