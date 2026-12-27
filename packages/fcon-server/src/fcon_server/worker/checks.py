"""A complete read's checks of the records its list lacked, run in its read task (newest-version-wins, design decision 7; ADR 0055).

Sealing infers no delete. When a complete read's list ends, its versions keep the list's asked
ticket (`Read.end_list`), and the records it lacked (`data.missing`) are fetched by key into the
same read, one request after another, `FIRST_ASK` keys and then `LATER_ASK` at a time, fewer when
their names would pass a frame header's share (`keys_fitting`, as an event seal's claim), which the
host splits into batches of the dataset's `fetch-batch-size`, exactly as an event seal's: the same
frame, budget and checks. Each request draws its own asked ticket and takes the connection's
sign-in anew. A record found is stored as read; "not there" as a delete; a key the source said
nothing about, or failed on for good, is set aside as "fetch failed" and noted with no ticket.
A batch that failed for now, or ran past the dataset's `fetch-time-limit`, is asked again by the
task's next try; after its last, what has no answer is kept, counted and logged, and the read
ends without it. A try is spent only when no more answers are stored at the attempt's end than
at its start. A budget's full window parks the task, a wait that counts as one without progress
under the same rule; the wait that would be its `MOST_WAITS_WITHOUT_PROGRESS`-th ends the checks
instead, what has no answer kept, counted and logged (convention 19): batches that only ever fail
for now never hold the version for ever.

Once 100 answers are stored, the first 100 in hash order judge the list: more than 50 still there
fails the read for good, as incomplete. A source that cannot fetch by key checks nothing: the
missing records are counted, logged and kept. Log lines give counts, never a key.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import cast

from fcon_sdk.values import Partition
from fcon_server.budgets import MustWait
from fcon_server.connections.for_tasks import TaskValues
from fcon_server.connections.named import of_slice
from fcon_server.connections.tokens import HandedToken, SignInFailed, SignInKit, WaitForSignIn
from fcon_server.data import lookups
from fcon_server.data.lookups import PinnedLookups
from fcon_server.data.missing import Answers, answers_since, missing_keys
from fcon_server.data.reading import Read
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.leases import renew
from fcon_server.engine.settings import Settings
from fcon_server.events.claims import FETCH_FAILED, keys_fitting, set_aside
from fcon_server.hosting import session
from fcon_server.hosting.calls import MOST_WAITS_WITHOUT_PROGRESS, Calls
from fcon_server.hosting.session import DatasetChecks, LogLine, ReadEnding, ReadRequest
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.dataset_settings import FetchSettings, fetch_settings
from fcon_server.worker.definitions import PartitionDefinition
from fcon_server.worker.handing import connection_values
from fcon_server.worker.hosts import Host, HostedCode, stopped_past
from fcon_server.worker.log_lines import TaskLogLines

log = logging.getLogger("fcon.worker")

FIRST_ASK = 100  # keys of a read's first request: the early stop can judge soon
LATER_ASK = 500  # keys of each request after
SAMPLE = 100  # the answers that judge whether the list is complete
MOST_STILL_THERE = 50  # of them, still there, before the list is taken as incomplete
INCOMPLETE_LIST = (
    "the source's list is incomplete: {count} of the first 100 records it left out are still there. "
    "Nothing was changed. Check the source, then run it again."
)
SAID_NOTHING = "the source said nothing about the record when asked for it by its key"


def _records(count: int) -> str:
    """'1 record was' or '3 records were'."""
    return "1 record was" if count == 1 else f"{count} records were"


def can_fetch(partition: PartitionDefinition) -> bool:
    """Whether the read's source fetches a record by its key: for a dataset read from a table, its row's source.

    A table's row fetches only where the package's library says its host fetches through a row's
    source (`fetches_by_row`): a package built with an earlier library counts as having no fetch.
    """
    table = cast(dict[str, object] | None, partition.definition.get("slices"))
    if table is not None and table.get("fetches_by_row") is not True:
        return False
    source = cast(dict[str, object] | None, of_slice(partition.definition, partition.values).get("source"))
    return source is not None and "fetch" in cast(list[str], source.get("implements", []))


@dataclass(frozen=True)
class Checks:
    """What a read task's checks run with: where, the claimed task, its host and code, its slice, its calls."""

    store: Store
    context: Context
    claimed: ClaimedTask
    engine: Settings
    sign_in_kit: SignInKit
    host: Host
    code: HostedCode
    partition: PartitionDefinition
    calls: Calls | None

    def fence(self, tx: Transaction) -> None:
        """Renews the task's lease in a transaction of the read: raises `LeaseLostError` once lost."""
        renew(tx, self.claimed, self.engine)

    def note(self, message: str) -> None:
        """Logs a line of the read's own, in the server's log and the task's."""
        log.info("read task %s of tenant %s: %s", self.claimed.id, self.claimed.tenant_id, message)
        keeper = TaskLogLines(self.store, self.context, self.claimed)
        keeper.keep([LogLine(keeper.now(), "INFO", "fcon.worker", message)])


@dataclass
class Checked:
    """How the checks ended: as a read ends, or for want of a token; whether they got on; the token last handed."""

    ending: ReadEnding | SignInFailed | WaitForSignIn
    got_on: bool = False
    handed: HandedToken | None = None


def count_missing(checks: Checks, read: Read) -> None:
    """Counts and logs the records a complete read lacked, when its source cannot fetch them: kept, never deleted."""
    with checks.store.transaction(checks.context) as tx:
        missing = missing_keys(tx, read.dataset, read.read_id, read.asked or 0)
    if missing:
        checks.note(
            f"{_records(len(missing))} missing from the list and not deleted, as the source can't fetch a record"
            " by its key: kept"
        )


def check_missing(checks: Checks, read: Read) -> Checked:
    """Fetches the records the read's list lacked, by key, into the read, from what is stored: how the checks ended.

    The list's end counts as progress for the budget, so its calls are never held against the first batch.
    """
    if read.list_asked is None:
        read.end_list(checks.fence)
        if checks.calls is not None:
            checks.calls.progressed()
    with checks.store.transaction(checks.context) as tx:
        pending = missing_keys(tx, read.dataset, read.read_id, cast(int, read.list_asked))
        answers = answers_since(tx, read.dataset, read.read_id, cast(int, read.list_asked) + 1)
        settings = fetch_settings(tx, checks.partition.dataset_id)
    if checks.calls is not None:  # a batch one window can't pay for says to lower its size
        checks.calls.batch = settings.batch_size
    return _Checking(checks, read, settings, answers, answers.count()).run(pending)


@dataclass
class _Checking:
    """One attempt's checks: what is stored so far, and the keys left without an answer for now."""

    checks: Checks
    read: Read
    settings: FetchSettings
    answers: Answers
    at_start: int
    unchecked: list[str] = field(default_factory=list[str])
    handed: HandedToken | None = None
    waited: ReadEnding | None = None  # the request that ended waiting for the budget's full window

    @property
    def got_on(self) -> bool:
        """Whether more answers are stored now than at the attempt's start."""
        return self.answers.count() > self.at_start

    def run(self, pending: list[str]) -> Checked:
        """Asks for the pending keys, request by request, until none is left, the list is judged, or a request ends otherwise."""
        while pending:
            if (incomplete := self._incomplete()) is not None:
                return incomplete
            size = keys_fitting(pending[: FIRST_ASK if not self.answers.count() else LATER_ASK])
            asked, pending = pending[:size], pending[size:]
            ended = self._ask(asked)
            if ended is not None:
                return ended
            if self.checks.host.is_spent or self.waited is not None:  # what is left waits for the next try
                self.unchecked += pending
                break
        return self._incomplete() or self._waiting() or self._ended()

    def _incomplete(self) -> Checked | None:
        """The read failed for good, once 100 answers are stored and more than 50 of the first found their record still there."""
        still = self.answers.still_there(SAMPLE)
        if still is None or still <= MOST_STILL_THERE:
            return None
        return Checked(ReadEnding("lasting", reason=INCOMPLETE_LIST.format(count=still)), self.got_on, self.handed)

    def _waiting(self) -> Checked | None:
        """The task parked for its budget, a wait without progress unless answers were stored; None when it did not wait.

        None too for what would be its `MOST_WAITS_WITHOUT_PROGRESS`-th wait without progress in a
        row, counted as the budget service does (`Calls.waits_after`): the checks end, what has no
        answer kept (`_ended`), so the three waits' failure never comes.
        """
        if self.waited is None:
            return None
        calls = cast(Calls, self.checks.calls)  # only a budgeted task's host waits
        waited = cast(MustWait, self.waited.waited)
        if not self.got_on and calls.waits_after(waited.until) >= MOST_WAITS_WITHOUT_PROGRESS:
            return None
        waited = replace(waited, progressed=self.got_on)
        return Checked(replace(self.waited, waited=waited), self.got_on, self.handed)

    def _ended(self) -> Checked:
        """Done, or tried again for what has no answer; after the last try, that is kept, counted and logged."""
        if self.unchecked:
            claimed = self.checks.claimed
            is_last = self.waited is not None or (
                not self.got_on and claimed.tries_spent + 1 >= self.checks.engine.tries
            )
            if not is_last:
                reason = f"{_records(len(self.unchecked))} missing from the list and could not be checked yet"
                ending = ReadEnding("passing", reason=reason, spends_try=not self.got_on)
                return Checked(ending, self.got_on, self.handed)
            self.checks.note(f"{_records(len(self.unchecked))} missing from the list and could not be checked: kept")
        return Checked(ReadEnding("done", complete=True), self.got_on, self.handed)

    def _ask(self, keys: Sequence[str]) -> Checked | None:
        """One request for `keys`, its answers stored; how the checks ended when the request did not end done."""
        checks = self.checks
        partition = checks.partition
        values = connection_values(
            checks.store, checks.context, of_slice(partition.definition, partition.values), checks.sign_in_kit
        )
        if not isinstance(values, TaskValues):
            return Checked(values, self.got_on, self.handed)
        self.handed = values.handed
        self.read.ask()
        ending = self._fetched(keys, values)
        with checks.store.transaction(checks.context) as tx:
            self.answers.add(answers_since(tx, self.read.dataset, self.read.read_id, cast(int, self.read.asked)))
        if ending.waited is not None:  # the budget's window is full: what is left waits for it
            self.waited = ending
        stopped = (ending.crash is not None and ending.crash.kind == "time_limit") or ending.waited is not None
        if not stopped and ending.outcome != "done":
            return Checked(ending, self.got_on, self.handed)
        failed = {key: each for each in ending.failed_fetches for key in each.keys}
        # a request stopped part way is asked again for what has no answer, but for a failure for good it reported
        for_good = [key for key in keys if key not in ending.answered and _for_good(failed, key, stopped=stopped)]
        self.unchecked += [key for key in keys if key not in ending.answered and key not in for_good]
        self._set_aside(for_good, {key: each.reason or "" for key, each in failed.items()})
        return None

    def _fetched(self, keys: Sequence[str], values: TaskValues) -> ReadEnding:
        """The host's fetch of `keys` into the read, stopped past the dataset's time limit for each batch."""
        checks, partition = self.checks, self.checks.partition
        code = checks.code
        request = ReadRequest(
            package=code.hosted.package,
            contract=code.contract,
            modules=(code.module,),
            dataset=partition.dataset_name.removeprefix(f"{partition.package}."),
            settings=values.settings,
            secrets=values.secrets,
            partition=Partition(partition.values) if partition.values else None,
            fetch=tuple(keys),
            fetch_batch_size=self.settings.batch_size,
            sign_in=values.sign_in,
            keeps_answers=True,
        )
        batches = -(-len(keys) // self.settings.batch_size)
        try:
            with stopped_past(checks.host, self.settings.time_limit.total_seconds() * batches):
                ending = session.run_read(
                    checks.host.process,
                    checks.claimed,
                    checks.engine,
                    self.read,
                    request,
                    DatasetChecks(fetches=True),  # only a source that fetches is asked
                    PinnedLookups(checks.store, checks.context, partition.package, lookups.of_read(checks.claimed.id)),
                    TaskLogLines(checks.store, checks.context, checks.claimed),
                    checks.calls,
                )
        except BaseException:
            checks.host.stop("protocol")  # it waits for an answer to a block that was not written
            raise
        if ending.crash is not None or checks.host.process.stopped_for is not None:
            checks.host.is_spent = True
        return ending

    def _set_aside(self, keys: Sequence[str], reasons: dict[str, str]) -> None:
        """Sets aside, as "fetch failed", the keys the source gave no answer for, for good, and notes them as asked.

        In one transaction, fenced by the task's lease: a key noted, so never asked again, is set aside.
        """
        if not keys:
            return

        def fenced_set_aside(tx: Transaction) -> None:
            self.checks.fence(tx)
            for key in keys:
                reason = reasons.get(key)
                why = (
                    SAID_NOTHING if reason is None else f"the record could not be fetched, it failed for good: {reason}"
                )
                set_aside(tx, self.checks.partition.dataset_id, key, (FETCH_FAILED, why))

        self.read.note_unanswered(keys, fenced_set_aside)
        self.answers.unanswered.update(keys)
        log.warning(
            "read task %s of tenant %s: %d records it lacked got no answer for good; set aside",
            self.checks.claimed.id,
            self.checks.claimed.tenant_id,
            len(keys),
        )


def _for_good(failed: dict[str, session.FailedFetch], key: str, *, stopped: bool) -> bool:
    """Whether a key without an answer has none for good: its batch failed for good, or a request run to its end said nothing.

    A key whose batch failed for now, or that a request stopped part way never reached, is asked again.
    """
    if key in failed:
        return failed[key].is_permanent
    return not stopped
