"""A host's lockdown, the first thing it does: its limits, no new privileges, no capability (host-isolation, decision 3).

`python -m fcon_sdk.boundary` and the install's load check call `lock_down` before importing any
package code, with the limits the worker passed in their arguments (`HostLimits.arguments`). On
Linux it also sets "no new privileges", so no program the package runs can gain a right, clears
every capability the process holds, and refuses tracing (`refuse_tracing`), so no other process of
its user can stop, trace or change it. The worker keeps its own few rights with `keep_only`
(design decision 5). The kernel's calls go through `ctypes`; numbers are from <linux/prctl.h> and
<linux/capability.h>. Elsewhere only the limits the platform has are set. Never imports the server
or the command line (R2.17).

Run as `python -I -m fcon_sdk.boundary.lockdown <limits>`, it is the isolation check's test host:
it locks itself down as a host does, then prints what the kernel says of it (`report`).
"""

import argparse
import ctypes
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# Capabilities by the kernel's numbers (<linux/capability.h>): the ones the product names.
CAP_CHOWN = 0  # hand a folder to another user
CAP_KILL = 5  # kill another user's process
CAP_SETGID = 6  # switch group
CAP_SETUID = 7  # switch user
CAP_SETPCAP = 8  # narrow the bounding set
_PR_SET_DUMPABLE = 4
_PR_CAPBSET_DROP = 24
_PR_SET_NO_NEW_PRIVS = 38
_PR_CAP_AMBIENT = 47
_PR_CAP_AMBIENT_CLEAR_ALL = 4
_CAPABILITY_VERSION_3 = 0x20080522  # two 32-bit words per set
_LAST_CAPABILITY = "/proc/sys/kernel/cap_last_cap"
_STATUS = "/proc/self/status"
_MB = 1024 * 1024


@dataclass(frozen=True)
class HostLimits:
    """What one host may use: address space in MB, processes of its user, open files; None leaves one as it is.

    A process limit counts every process of the host's user, so the worker gives one only to a host
    of a user of its own (design decision 6).
    """

    memory_mb: int | None
    processes: int | None
    open_files: int | None

    def arguments(self) -> list[str]:
        """The host's command-line arguments that carry these limits, read back by `limits_of`."""
        given = (("--memory-mb", self.memory_mb), ("--processes", self.processes), ("--open-files", self.open_files))
        return [part for flag, value in given if value is not None for part in (flag, str(value))]


def limits_of(arguments: Sequence[str]) -> HostLimits:
    """The limits a host was started with, from its command-line arguments."""
    parser = argparse.ArgumentParser(add_help=False)
    for flag in ("--memory-mb", "--processes", "--open-files"):
        parser.add_argument(flag, type=int)
    parsed = parser.parse_args(arguments)
    return HostLimits(parsed.memory_mb, parsed.processes, parsed.open_files)


def package_path(environment: Mapping[str, str]) -> list[str]:
    """The package's folders `PYTHONPATH` names: a process started with `-I` puts them on its path itself, once locked down."""
    return [folder for folder in environment.get("PYTHONPATH", "").split(os.pathsep) if folder]


def lock_down(limits: HostLimits) -> None:
    """Sets the host's limits, soft and hard, then, on Linux, no tracing, "no new privileges" and no capability at all.

    A hard limit can't be raised again without a right the host no longer has, so package code
    can't undo any of it.
    """
    _set_limits(limits)
    if sys.platform == "linux":  # pragma: no branch  # the kernel's interface is Linux's
        refuse_tracing()
        _prctl(_PR_SET_NO_NEW_PRIVS, 1)
        keep_only(frozenset())


def refuse_tracing() -> None:
    """Makes this process not dumpable (Linux; elsewhere nothing): no process of its own user may trace it, read or change its memory.

    Only a process with a right its user lacks still can. A program it runs later is dumpable
    again, as the kernel sets at `execve`.
    """
    if sys.platform == "linux":  # pragma: no branch  # the kernel's interface is Linux's
        _prctl(_PR_SET_DUMPABLE, 0)


def _set_limits(limits: HostLimits) -> None:
    """Sets each limit given, soft and hard; a platform without `resource` (Windows) has none to set."""
    if sys.platform == "win32":  # pragma: no cover  # no `resource` module there
        return
    import resource  # POSIX only, so imported where Windows never reaches

    given = (
        (resource.RLIMIT_AS, None if limits.memory_mb is None else limits.memory_mb * _MB),
        (resource.RLIMIT_NPROC, limits.processes),
        (resource.RLIMIT_NOFILE, limits.open_files),
    )
    for which, value in given:
        if value is not None:
            resource.setrlimit(which, (value, value))


class _Header(ctypes.Structure):
    """`struct __user_cap_header_struct`: which version of the call, and of which process (0: this one)."""

    _fields_ = (("version", ctypes.c_uint32), ("pid", ctypes.c_int))


class _Data(ctypes.Structure):
    """`struct __user_cap_data_struct`: one 32-bit word of each set; version 3 takes two."""

    _fields_ = (("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32), ("inheritable", ctypes.c_uint32))


def _libc() -> ctypes.CDLL:
    """The C library of this process, its calls setting `errno`."""
    return ctypes.CDLL(None, use_errno=True)


def _checked(result: int) -> None:
    """Raises the `OSError` a failed system call left in `errno`."""
    if result != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))


def _prctl(option: int, argument: int) -> None:
    """Calls `prctl(option, argument, 0, 0, 0)`."""
    zero = ctypes.c_ulong(0)
    _checked(_libc().prctl(option, ctypes.c_ulong(argument), zero, zero, zero))


def _capability_data() -> ctypes.Array[_Data]:
    """This process's capability sets, as `capget` gives them."""
    data = (_Data * 2)()
    _checked(_libc().capget(ctypes.byref(_Header(_CAPABILITY_VERSION_3, 0)), data))
    return data


def held_capabilities() -> frozenset[int]:
    """The capabilities this process holds in effect now (Linux; none elsewhere)."""
    if sys.platform != "linux":  # pragma: no cover  # the kernel's interface is Linux's
        return frozenset()
    data = _capability_data()
    words = data[0].effective | data[1].effective << 32
    return frozenset(number for number in range(64) if words >> number & 1)


def keep_only(kept: frozenset[int]) -> None:
    """Keeps only the `kept` capabilities this process holds, and none to hand on (Linux).

    With `CAP_SETPCAP` held, every other capability leaves the bounding set too, so no program
    run later can regain one; without it, the bounding set is left (no new privileges, set by a
    host, makes it moot). The ambient set is cleared and the inheritable set emptied.
    """
    if CAP_SETPCAP in held_capabilities():
        with open(_LAST_CAPABILITY, encoding="ascii") as last:
            for number in range(int(last.read()) + 1):
                if number not in kept:
                    _prctl(_PR_CAPBSET_DROP, number)
    _prctl(_PR_CAP_AMBIENT, _PR_CAP_AMBIENT_CLEAR_ALL)
    data = _capability_data()
    for index in range(2):
        word = sum(1 << (number - 32 * index) for number in kept if 32 * index <= number < 32 * (index + 1))
        data[index].effective &= word
        data[index].permitted &= word
        data[index].inheritable = 0
    _checked(_libc().capset(ctypes.byref(_Header(_CAPABILITY_VERSION_3, 0)), data))


def _no_new_privileges() -> bool:
    """Whether "no new privileges" is set on this process, as /proc says (Linux)."""
    with open(_STATUS, encoding="ascii") as status:
        return any(line.split() == ["NoNewPrivs:", "1"] for line in status)


def report() -> dict[str, object]:
    """What the kernel says of this process: its user, group and other groups, the capabilities it holds, and "no new privileges".

    The last two are Linux's: elsewhere no capability and False.
    """
    linux = sys.platform == "linux"
    return {
        "uid": os.getuid() if linux else None,
        "gid": os.getgid() if linux else None,
        "groups": sorted(os.getgroups()) if linux else [],
        "capabilities": sorted(held_capabilities()),
        "no_new_privileges": _no_new_privileges() if linux else False,
    }


def main(arguments: Sequence[str]) -> None:
    """The isolation check's test host: locks down with the limits in `arguments`, then prints its `report` as JSON."""
    lock_down(limits_of(arguments))
    print(json.dumps(report()))


if __name__ == "__main__":  # pragma: no cover - run by the isolation check, in a process of its own
    main(sys.argv[1:])
