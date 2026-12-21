"""A worker's hosts: a pool of single-task hosts per package version (engine-workers, design decision 3).

A task takes a host of its version: an idle one, warm, when there is one, else a new one. A
host serves one task at a time, so a crash is always one task's. When the task ends, the host
goes back to its version's idle hosts, unless it is spent (it crashed, was killed or broke the
protocol): a spent host is never reused. A host never serves two tenants (#53's rule): hosts are
kept by tenant and version, so a secret one tenant's task handed a host never reaches another's.
The pool has at most `size` hosts, the worker's tasks at once: to start one when it is full, it
stops an idle host of another tenant or version. Idle hosts stop with the worker. On a production
worker an idle host is also stopped to free its pool user (`stop_one_idle`; host-isolation).

A switch's target is started ahead of its first task (package-switch, design decision 3):
`start_idle` starts a host in a free slot, or one freed by stopping an idle host, and keeps it
idle for the version's first task; with every slot busy, there is no free host slot. The versions
hosted change as switches take effect (`replace_code`): an idle host of a version no longer
hosted is stopped, and so is a busy one once its task gives it back.
"""

import threading
from collections.abc import Mapping

from fcon_server.hosting.process import AS_THE_WORKER, HostSetup
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import Host, HostedCode, start_host


class NoFreeSlotError(Exception):
    """Every host slot of the worker runs a task: no host can be started ahead."""

    def __init__(self) -> None:
        super().__init__("no free host slot")


class HostPool:
    """The hosts of a worker's package versions, at most `size` of them, started as `setup` says; the task threads share it."""

    def __init__(self, code_of: Mapping[Hosted, HostedCode], size: int, setup: HostSetup = AS_THE_WORKER) -> None:
        self._code_of = dict(code_of)
        self._size = size
        self._setup = setup
        self._idle: dict[tuple[str, Hosted], list[Host]] = {}
        self._busy = 0
        self._lock = threading.Lock()

    @property
    def code_of(self) -> Mapping[Hosted, HostedCode]:
        """The versions hosted now and where each one's code is; a mapping a later `replace_code` leaves as it was."""
        return self._code_of

    def code(self, hosted: Hosted) -> HostedCode:
        """Where the hosted version's code is."""
        return self._code_of[hosted]

    def replace_code(self, code_of: Mapping[Hosted, HostedCode]) -> None:
        """Hosts the versions of `code_of` from now on; stops the idle hosts of the others."""
        with self._lock:
            self._code_of = dict(code_of)
            dropped = [key for key in self._idle if key[1] not in self._code_of]
            stopped = [host for key in dropped for host in self._idle.pop(key)]
        for host in stopped:
            host.close()

    def start_idle(self, tenant_id: str, code: HostedCode) -> Host:
        """Starts a host of `code` ahead of its version's first task and keeps it idle for the tenant; gives it.

        Takes a free slot, or stops an idle host to free one. Raises `NoFreeSlotError` when every
        slot runs a task.
        """
        with self._lock:
            idle_count = sum(len(idle) for idle in self._idle.values())
            if self._busy + idle_count >= self._size and idle_count == 0:
                raise NoFreeSlotError
            self._busy += 1
            to_stop = self._room_for_one()
        try:
            if to_stop is not None:
                to_stop.close()
            host = start_host(code, self._setup)
        finally:
            with self._lock:
                self._busy -= 1
        with self._lock:
            self._idle.setdefault((tenant_id, code.hosted), []).append(host)
        return host

    def take(self, tenant_id: str, hosted: Hosted) -> Host:
        """A host of the version for one task of the tenant: an idle one of theirs when there is one, else a new one."""
        ended: list[Host] = []
        with self._lock:
            self._busy += 1
            idle = self._idle.get((tenant_id, hosted), [])
            while idle:
                host = idle.pop()
                if host.process.is_running():
                    return host
                ended.append(host)  # it died between tasks: no task's crash
            to_stop = self._room_for_one()
        try:
            for each in ended if to_stop is None else [*ended, to_stop]:
                each.close()
            return start_host(self._code_of[hosted], self._setup)
        except BaseException:
            with self._lock:
                self._busy -= 1
            raise

    def _room_for_one(self) -> Host | None:
        """An idle host taken out to make room for a new one when the pool is full; None when there is room.

        A full pool has an idle host: no more tasks than `size` run at once, each on one host.
        """
        idle_count = sum(len(idle) for idle in self._idle.values())
        if self._busy + idle_count <= self._size:
            return None
        return next((idle.pop() for idle in self._idle.values() if idle), None)

    def give_back(self, tenant_id: str, hosted: Hosted, host: Host) -> None:
        """Takes the host back once its task has ended: idle for the tenant's next task of its version, or ended if spent or no longer hosted."""
        with self._lock:
            self._busy -= 1
            if not host.is_spent and hosted in self._code_of:
                self._idle.setdefault((tenant_id, hosted), []).append(host)
                return
        host.close()

    def stop_one_idle(self) -> bool:
        """Stops one idle host, of any tenant or version, so its pool user is free for another; False when none is idle."""
        with self._lock:
            host = next((idle.pop() for idle in self._idle.values() if idle), None)
        if host is None:
            return False
        host.close()
        return True

    def stop_all(self) -> None:
        """Stops every idle host, as the worker stops."""
        with self._lock:
            hosts = [host for idle in self._idle.values() for host in idle]
            self._idle.clear()
        for host in hosts:
            host.close()
