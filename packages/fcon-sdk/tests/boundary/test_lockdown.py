"""A host's lockdown at its start: its limits, no new privileges, no capability (host-isolation, task 3.1).

Each lockdown runs in a child process of its own, since it can't be undone; the child prints
what its kernel says of it. The kernel's interface is Linux's: elsewhere only the limits apply.
"""

import ctypes
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from fcon_sdk.boundary import lockdown
from fcon_sdk.boundary.lockdown import (
    CAP_CHOWN,
    CAP_KILL,
    CAP_SETGID,
    CAP_SETPCAP,
    CAP_SETUID,
    HostLimits,
    held_capabilities,
    keep_only,
    limits_of,
    report,
)

LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="capabilities and no new privileges are Linux's")


def _in_a_child(code: str) -> dict[str, object]:
    """What a child process running `code` prints as JSON."""
    finished = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, check=True, timeout=60
    )
    return json.loads(finished.stdout)


_STATUS = """
    def status():
        lines = open("/proc/self/status").read().splitlines()
        return dict(line.split(":\\t", 1) for line in lines if ":\\t" in line)
"""


@LINUX_ONLY
def test_a_locked_down_process_has_no_new_privileges_no_capability_and_its_limits() -> None:
    seen = _in_a_child(
        _STATUS
        + """
    import json, resource
    from fcon_sdk.boundary.lockdown import HostLimits, lock_down
    lock_down(HostLimits(memory_mb=2048, processes=None, open_files=64))
    s = status()
    print(json.dumps({
        "no_new_privs": s["NoNewPrivs"].strip(),
        "effective": s["CapEff"].strip(),
        "permitted": s["CapPrm"].strip(),
        "inheritable": s["CapInh"].strip(),
        "ambient": s["CapAmb"].strip(),
        "memory": resource.getrlimit(resource.RLIMIT_AS),
        "files": resource.getrlimit(resource.RLIMIT_NOFILE),
    }))
    """
    )
    nothing = "0" * 16
    assert seen["no_new_privs"] == "1"
    assert (seen["effective"], seen["permitted"], seen["inheritable"], seen["ambient"]) == (nothing,) * 4
    assert seen["memory"] == [2048 * 1024 * 1024] * 2
    assert seen["files"] == [64, 64]


_DUMPABLE = """
    import ctypes, json
    dumpable = lambda: ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE: 1 when its own user may trace it
    before = dumpable()
"""


@LINUX_ONLY
def test_a_locked_down_process_cannot_be_traced_by_its_own_user() -> None:
    seen = _in_a_child(
        _DUMPABLE
        + """
    from fcon_sdk.boundary.lockdown import HostLimits, lock_down
    lock_down(HostLimits(memory_mb=None, processes=None, open_files=None))
    print(json.dumps([before, dumpable()]))
    """
    )
    assert seen == [1, 0]


@LINUX_ONLY
def test_a_process_that_refuses_tracing_cannot_be_traced_by_its_own_user() -> None:
    seen = _in_a_child(
        _DUMPABLE
        + """
    from fcon_sdk.boundary.lockdown import refuse_tracing
    refuse_tracing()
    print(json.dumps([before, dumpable()]))
    """
    )
    assert seen == [1, 0]


@LINUX_ONLY
def test_package_code_cannot_raise_a_limit_once_locked_down() -> None:
    seen = _in_a_child("""
    import json, resource
    from fcon_sdk.boundary.lockdown import HostLimits, lock_down
    lock_down(HostLimits(memory_mb=None, processes=None, open_files=64))
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
        raised = True
    except ValueError:
        raised = False
    print(json.dumps({"raised": raised}))
    """)
    assert seen == {"raised": False}


@LINUX_ONLY
def test_a_process_limit_is_set_only_when_given() -> None:
    seen = _in_a_child("""
    import json, resource
    from fcon_sdk.boundary.lockdown import HostLimits, lock_down
    before = resource.getrlimit(resource.RLIMIT_NPROC)
    lock_down(HostLimits(memory_mb=None, processes=None, open_files=None))
    unchanged = resource.getrlimit(resource.RLIMIT_NPROC) == before
    lock_down(HostLimits(memory_mb=None, processes=50, open_files=None))
    print(json.dumps({"unchanged": unchanged, "after": resource.getrlimit(resource.RLIMIT_NPROC)}))
    """)
    assert seen == {"unchanged": True, "after": [50, 50]}


@LINUX_ONLY
def test_keeping_some_capabilities_keeps_only_those_held() -> None:
    seen = _in_a_child("""
    import json
    from fcon_sdk.boundary.lockdown import CAP_CHOWN, CAP_SETUID, held_capabilities, keep_only
    keep_only(frozenset({CAP_SETUID, CAP_CHOWN}))
    print(json.dumps(sorted(held_capabilities())))
    """)
    if held_capabilities() >= {CAP_SETUID, CAP_CHOWN}:  # root, as in the isolation job
        assert seen == sorted([CAP_SETUID, CAP_CHOWN])
    else:  # an ordinary user holds none, and keeping gains none
        assert seen == []


@LINUX_ONLY
def test_keeping_some_capabilities_drops_the_others_from_the_bounding_set_when_it_may() -> None:
    seen = _in_a_child("""
    import json
    from fcon_sdk.boundary.lockdown import CAP_SETUID, keep_only
    keep_only(frozenset({CAP_SETUID}))
    print(json.dumps(open("/proc/self/status").read().split("CapBnd:\\t")[1].split()[0]))
    """)
    if CAP_SETPCAP in held_capabilities():  # root: the bounding set narrows to what is kept
        assert int(str(seen), 16) == 1 << CAP_SETUID
    else:  # without the right to narrow it, the bounding set is left as it was
        assert seen == _bounding()


def _bounding() -> str:
    """This process's bounding set, as /proc gives it."""
    with open("/proc/self/status", encoding="ascii") as status:
        return next(line.split()[1] for line in status if line.startswith("CapBnd"))


def test_the_limits_go_to_the_host_as_arguments_and_back() -> None:
    limits = HostLimits(memory_mb=4096, processes=256, open_files=1024)
    assert limits_of(limits.arguments()) == limits
    assert limits_of(HostLimits(memory_mb=None, processes=None, open_files=None).arguments()) == HostLimits(
        None, None, None
    )
    assert limits_of([]) == HostLimits(None, None, None)


def test_the_capabilities_a_worker_keeps_are_named_by_the_kernels_numbers() -> None:
    assert (CAP_CHOWN, CAP_KILL, CAP_SETGID, CAP_SETUID, CAP_SETPCAP) == (0, 5, 6, 7, 8)


@LINUX_ONLY
def test_a_call_the_kernel_refuses_raises_its_error() -> None:
    from fcon_sdk.boundary import lockdown  # its private call, tested alone

    with pytest.raises(OSError, match="Invalid argument"):
        lockdown._prctl(-1, 0)  # pyright: ignore[reportPrivateUsage]


def test_a_process_reports_its_user_groups_capabilities_and_privileges() -> None:
    seen = report()
    if sys.platform == "linux":
        assert seen["uid"] == os.getuid()
        assert seen["capabilities"] == sorted(held_capabilities())
        assert isinstance(seen["no_new_privileges"], bool)
    else:  # elsewhere the kernel's words are Linux's alone
        assert seen["capabilities"] == []


@LINUX_ONLY
def test_a_test_host_locks_itself_down_then_reports_what_the_kernel_says_of_it() -> None:
    finished = subprocess.run(
        [sys.executable, "-I", "-m", "fcon_sdk.boundary.lockdown", "--open-files", "64"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    seen = json.loads(finished.stdout)
    assert (seen["uid"], seen["gid"]) == (os.getuid(), os.getgid())
    assert seen["capabilities"] == []
    assert seen["no_new_privileges"] is True


class FakeKernel:
    """A C library whose calls succeed, keeping each `prctl` asked: a real drop needs root and can't be undone."""

    def __init__(self) -> None:
        self.asked: list[tuple[int, int]] = []

    def prctl(self, option: int, argument: ctypes.c_ulong, *_zeros: object) -> int:
        self.asked.append((option, argument.value))
        return 0

    def capget(self, *_arguments: object) -> int:
        return 0

    def capset(self, *_arguments: object) -> int:
        return 0


def test_a_process_that_may_drops_every_other_capability_from_its_bounding_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    last = tmp_path / "cap_last_cap"
    last.write_text("8\n", encoding="ascii")
    kernel = FakeKernel()
    monkeypatch.setattr(lockdown, "_LAST_CAPABILITY", str(last))
    monkeypatch.setattr(lockdown, "_libc", lambda: kernel)
    monkeypatch.setattr(lockdown, "held_capabilities", lambda: frozenset({CAP_SETPCAP, CAP_SETUID}))

    keep_only(frozenset({CAP_CHOWN, CAP_KILL, CAP_SETGID, CAP_SETUID}))

    drop_from_bounding_set = 24  # PR_CAPBSET_DROP
    assert [each for option, each in kernel.asked if option == drop_from_bounding_set] == [1, 2, 3, 4, 8]
