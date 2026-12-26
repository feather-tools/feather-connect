"""How the approval gate reaches a delivery's package on a worker: through its host, a frame a question (approval-gate, decision 1).

The deliver task (`deliveries`) makes one per attempt and hands it to `fcon_server.delivery.gate`.
Each question is held to a block's time limit. A question the host did not answer raises
`UnansweredError` with the ending, which the task then ends as it ends a block's; but a destination that
could not be read, its host still at work, raises the gate's own `CannotReadError`.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.boundary.secrets import Redactor
from fcon_sdk.changes import ChangeBlock, Record
from fcon_server.data.lookups import PinnedLookups
from fcon_server.delivery.gate_host import CannotReadError, Written
from fcon_server.engine.claims import ClaimedTask
from fcon_server.hosting import judging, session
from fcon_server.hosting.calls import Calls
from fcon_server.hosting.judging import CurrentValues
from fcon_server.hosting.session import DeliverEnding, DeliverRequest, PackageLog
from fcon_server.worker.hosts import Host, stopped_past


class UnansweredError(Exception):
    """The host did not answer: its `ending` says how the task ends."""

    def __init__(self, ending: DeliverEnding) -> None:
        super().__init__(ending.outcome)
        self.ending = ending


@dataclass(frozen=True)
class HostAsked:
    """The host of one attempt, as the gate asks it: a `fcon_server.delivery.gate_host.GateHost`."""

    host: Host
    claimed: ClaimedTask
    request: DeliverRequest
    package_log: PackageLog
    lookups: PinnedLookups
    time_limit_s: float
    calls: Calls | None = None  # the task's, when its route names a budget: every question's calls count

    @property
    def mask(self) -> Redactor:
        """What masks the connection's secrets."""
        return Redactor(self.request.secrets.values())

    def _asked[Answer](self, ask: Callable[[], Answer | DeliverEnding]) -> Answer | DeliverEnding:
        """The host's answer within a block's time limit; a host that ended or was stopped takes no other task."""
        with stopped_past(self.host, self.time_limit_s):
            answer = ask()
        if isinstance(answer, DeliverEnding) and self._is_gone(answer):
            self.host.is_spent = True
        return answer

    def _is_gone(self, ending: DeliverEnding) -> bool:
        """Whether the host ended, or the session stopped it."""
        return ending.crash is not None or self.host.process.stopped_for is not None

    def shape(self, block: ChangeBlock, preconditions: frozenset[str]) -> ShapedBlock:
        """The pieces the route's transforms make of the block; raises `UnansweredError`."""
        answer = self._asked(
            lambda: judging.run_shape(
                self.host.process,
                self.claimed,
                self.request,
                block,
                preconditions=preconditions,
                package_log=self.package_log,
                lookups=self.lookups,
                calls=self.calls,
            )
        )
        if isinstance(answer, DeliverEnding):
            raise UnansweredError(answer)
        return answer

    def current(self, block: ChangeBlock) -> Mapping[str, Record | None] | None:
        """What the destination has of the block's pieces, None when its connector can't say; raises `CannotReadError`.

        A host that is gone, a token turned down, or a wait for the route's budget raises `UnansweredError`: no question would be
        answered after it.
        """
        answer = self._asked(
            lambda: judging.run_current(
                self.host.process, self.claimed, self.request, block, self.package_log, self.lookups, self.calls
            )
        )
        if isinstance(answer, DeliverEnding):
            if self._is_gone(answer) or answer.outcome not in {"passing", "lasting"}:
                raise UnansweredError(answer)
            raise CannotReadError(answer.reason or "the destination could not be read", answer.retry_after)
        return answer.records if isinstance(answer, CurrentValues) else None

    def write(self, block: ChangeBlock) -> Written:
        """Writes the block's pieces as they are; raises `UnansweredError`."""
        ending = self._asked(
            lambda: session.run_ready(
                self.host.process, self.claimed, self.request, block, self.package_log, self.lookups, self.calls
            )
        )
        if ending.outcome != "done":
            raise UnansweredError(ending)
        return Written(ending.pieces, ending.outcomes)
