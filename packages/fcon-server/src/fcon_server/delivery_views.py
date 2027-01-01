"""What a delivery's page prints: where it went, its counts, its attempts, the destination's answers and what was sent (dashboard-pages, #174, #188).

`delivery_view` takes what `fcon_server.delivery.one_delivery` read and gives a frozen dataclass of
texts, addresses and forms, so the template only prints. What was sent is told as a hold tells
what would be (`change_views`), with nothing to decide. A failed
delivery whose task failed too has Retry: its task belongs to no run, so it has no page of its own.
A waiting, held or failed one has Skip, as has one being tried again, between its tries, with a
warning that an earlier try may have sent part of it; a failed one has Supersede by a later delivery of its slice
that holds all of it; each always asks why (#209, point 12b). One being tried again is shown
`retrying`, with the try it was, its last error and its next try.
"""

from dataclasses import dataclass, replace
from typing import get_args

from fcon_server.change_views import ChangeLine, change_line
from fcon_server.delivery.one_delivery import AnswersPage, Attempt, Later, Other, ShownDelivery, WaitingHolds
from fcon_server.delivery.operating import is_stuck_reverse
from fcon_server.delivery.recording import Outcome
from fcon_server.delivery.sent_changes import LeftOut
from fcon_server.route_views import (
    ROUTE_FIELD,
    TRIED_AGAIN,
    choices,
    delivery_path,
    retrying_line,
    route_path,
    slice_link,
    state_words,
)
from fcon_server.run_views import (
    AFTER_FIELD,
    HOLDS_PATH,
    ROUTES_PATH,
    ActionForm,
    Choice,
    Fields,
    Link,
    Shell,
    Who,
    address,
    lasted,
    shell,
    when,
)

OUTCOME_FIELD, KEY_FIELD, TASK_FIELD, BY_FIELD = "outcome", "key", "task", "by"
SKIPPED_FROM = frozenset({"waiting", "held", "failed"})  # the states the ledger skips a delivery from
NO_LATER = "No later delivery of this slice holds everything, so none can supersede it."
GIVE_UP_WARNING = "Giving up leaves the delivery applied, and the destination may be left half undone: check it there."
SKIP_WARNING = (
    "An earlier try may have sent part of it: the destination may hold some of its records. Skipping it sends the"
    " slice as it stands now instead, and its reason says so."
)
OUTCOMES: tuple[str, ...] = get_args(Outcome.__value__)
_OPS = {"upsert": "written", "delete": "deleted"}  # what the destination was asked to do with the record


@dataclass(frozen=True)
class AnswersAsked:
    """How a delivery's answers were asked for: of an outcome, of a record's key, and from which place on."""

    outcome: str | None = None
    key: str = ""
    after: str = ""

    @property
    def fields(self) -> Fields:
        """The narrowing and the place, as the page's address carries them."""
        return ((OUTCOME_FIELD, self.outcome or ""), (KEY_FIELD, self.key), (AFTER_FIELD, self.after))


@dataclass(frozen=True)
class CountShown:
    """One of a delivery's counts of changes, by its name."""

    name: str
    number: int


@dataclass(frozen=True)
class AttemptLine:
    """A try at the delivery."""

    number: int
    started_at: str
    took: str
    state: str
    error: str
    error_kind: str | None


@dataclass(frozen=True)
class AnswerLine:
    """What the destination answered for one record."""

    key: str
    asked: str
    outcome: str
    badge: str
    destination_id: str
    reason: str


@dataclass(frozen=True)
class LeftOutShown:
    """What a slice's replacement removed by leaving it out: how many records, in words, and the first of them."""

    says: str
    changes: tuple[ChangeLine, ...]


@dataclass(frozen=True)
class SupersedeForm:
    """Supersede: where it posts, the version it names, and the later deliveries it may choose by."""

    action: str
    version: int
    choices: tuple[Choice, ...]


@dataclass(frozen=True)
class DeliveryView:
    """A delivery's page; `skip` and `supersede` are None where the ledger would refuse them, `no_later` says why Supersede is missing."""

    shell: Shell
    state: str
    detail: str | None
    route: Link
    slice: Link
    version: Link | None
    kind: str
    made_at: str
    others: tuple[tuple[str, Link], ...]
    retry: ActionForm | None
    skip: ActionForm | None
    skip_warning: str | None
    supersede: SupersedeForm | None
    no_later: str | None
    undo_again: ActionForm | None
    give_up_undo: ActionForm | None
    give_up_warning: str | None
    counts: tuple[CountShown, ...]
    attempts: tuple[AttemptLine, ...]
    outcomes: tuple[Choice, ...]
    key: str
    answers: tuple[AnswerLine, ...]
    no_answer: str
    sent_note: str
    changes: tuple[ChangeLine, ...]
    no_change: str
    left_out: LeftOutShown | None
    more: Link | None
    first: Link | None
    alert: str | None
    not_tried: str


NO_ANSWER = "No answer yet, or its answers are no longer kept."
NO_MATCH = "No answer matches."
SENT_NOTE = (
    "The records answered above: open one for what was sent, beside its source's record then and what was there before."
)
HIDDEN_NOTE = "What was sent is shown only to people who may see personal data. Here is each record's key and what was done with it."
APPROVED_NOTE = (
    "A person approved them. What the approver was shown of the destination is kept only until they are sent, so it is"
    " not here."
)
NOTHING_SENT = "Nothing has been sent yet."
NEVER_SENT = "Nothing was sent: the delivery is {state}."
MAY_HAVE_SENT = (
    "The delivery is {state}. It was tried and no answer was kept, so the destination may have taken some of it."
)
REJECTED = "Nothing was sent: an approver rejected the delivery."
NOT_TRIED, NEVER_TRIED = "Not tried yet.", "Never tried."
NOTHING_ANSWERED = "No answer: nothing was sent."
NO_ANSWER_KEPT = "No answer was kept."
_NO_LONGER_SENT = ("skipped", "superseded", "lost")  # a delivery in these states is not tried again
LEFT_OUT_UNKNOWN = (
    "Replacing the slice also removed any record the delivery left out; which ones can no longer be told here."
)
NOT_KEPT = "What was sent is no longer kept."
NO_CHANGE = "No change matches."
NONE_SO_FAR = "None so far: there are more answers to look through."


def _counts(delivery: ShownDelivery) -> tuple[CountShown, ...]:
    """The counts of the delivery's changes, by the commands' names."""
    counts = delivery.counts
    return (
        CountShown("Applied", counts.applied),
        CountShown("Already current", counts.already_current),
        CountShown("Refused", counts.refused),
        CountShown("Set aside", counts.set_aside),
        CountShown("Waiting for approval", counts.waiting_approval),
        CountShown("Waiting for a parent", counts.waiting_parent),
        CountShown("Waiting for an earlier change", counts.waiting_earlier),
        CountShown("Replaced", counts.replaced),
    )


def _attempt_line(attempt: Attempt) -> AttemptLine:
    """An attempt's row."""
    return AttemptLine(
        number=attempt.number,
        started_at=when(attempt.started_at),
        took="" if attempt.ended_at is None else lasted(attempt.ended_at - attempt.started_at),
        state=attempt.state,
        error=attempt.error or "",
        error_kind=attempt.error_kind,
    )


def _others(delivery: ShownDelivery) -> tuple[tuple[str, Link], ...]:
    """The hold that decides it, and the other deliveries this one names, each under what it is to it."""
    named: tuple[tuple[str, Other | None], ...] = (
        ("Waits behind", delivery.waits_behind),
        ("Superseded by", delivery.superseded_by),
        ("Sends again", delivery.replay_of),
        ("Caught up by", delivery.caught_up_by),
    )
    held = () if delivery.holds is None else (("Decided in", _holds_link(delivery.route, delivery.holds)),)
    return held + tuple(
        (what, Link("a delivery" if each.version is None else f"version {each.version}", delivery_path(each.id)))
        for what, each in named
        if each is not None
    )


def _holds_link(route: str, holds: WaitingHolds) -> Link:
    """The hold that waits, or the route's holds when the delivery has more than one."""
    if holds.count == 1:
        return Link("its hold", f"{HOLDS_PATH}/{holds.first}")
    return Link(f"{holds.count} holds", address(HOLDS_PATH, ((ROUTE_FIELD, route),)))


def _retry_form(who: Who, delivery: ShownDelivery) -> ActionForm | None:
    """Retry, for a failed delivery whose task failed: it requeues the task, as `fcon retry` does."""
    task = delivery.last_task
    if task is None or task.state != "failed":
        return None
    return ActionForm(
        f"{delivery_path(delivery.id)}/retry",
        "Retry",
        version=task.row_version,
        fields=((TASK_FIELD, str(task.id)),),
        asks_reason=who.protected,
    )


def _skip_form(delivery: ShownDelivery) -> ActionForm | None:
    """Skip, for a delivery the ledger skips, one being tried again included, always asking why."""
    if delivery.state not in SKIPPED_FROM and delivery.retrying is None:
        return None
    return ActionForm(
        f"{delivery_path(delivery.id)}/skip",
        "Skip",
        version=delivery.row_version,
        asks_reason=True,
        is_quiet=True,
        reason_id="skip-reason",
    )


def _undo_forms(delivery: ShownDelivery) -> tuple[ActionForm, ActionForm] | None:
    """Try the undo again, and give it up, for an undo that used its tries, each always asking why (#202 group 2 D)."""
    if not is_stuck_reverse(delivery.state, delivery.reason):
        return None
    path = delivery_path(delivery.id)
    again = ActionForm(
        f"{path}/undo-again",
        "Try the undo again",
        version=delivery.row_version,
        asks_reason=True,
        reason_id="undo-again-reason",
    )
    give_up = ActionForm(
        f"{path}/give-up-undo",
        "Give up the undo",
        version=delivery.row_version,
        asks_reason=True,
        is_quiet=True,
        reason_id="give-up-reason",
    )
    return again, give_up


def _later_text(later: Later) -> str:
    """A later delivery as Supersede offers it: its version, or "a delivery", and its state."""
    return f"{'a delivery' if later.version is None else f'version {later.version}'}, {later.state}"


def _supersede_form(delivery: ShownDelivery) -> SupersedeForm | None:
    """Supersede, for a failed delivery with a later one of its slice that holds all of it."""
    if delivery.state != "failed" or not delivery.later:
        return None
    offered = tuple(Choice(str(each.id), _later_text(each), is_chosen=False) for each in delivery.later)
    return SupersedeForm(f"{delivery_path(delivery.id)}/supersede", delivery.row_version, offered)


def _detail(delivery: ShownDelivery) -> str | None:
    """Why the delivery stands as it does, how far one being tried again has got, or that a failed one is to be tried again."""
    if delivery.retrying is not None:
        return retrying_line(delivery.retrying)
    task = delivery.last_task
    if task is not None and task.state != "failed":
        return "A worker will try it again."
    if delivery.state == "failed" and delivery.reason is None and delivery.attempts:
        return delivery.attempts[-1].error
    return delivery.reason


def _version_link(delivery: ShownDelivery, placed: Link) -> Link | None:
    """The version it sends, compared with the one before; None for one that sends a state or records."""
    if delivery.version is None:
        return None
    compared = (("from", str(delivery.version - 1)), ("to", str(delivery.version)))
    return Link(str(delivery.version), address(f"{placed.href}/compare", compared))


def _is_over_unanswered(delivery: ShownDelivery) -> bool:
    """Whether the delivery is not tried again and the destination answered nothing of it."""
    counts = delivery.counts
    return delivery.state in _NO_LONGER_SENT and not counts.applied + counts.already_current + counts.refused


def _was_tried(delivery: ShownDelivery) -> bool:
    """Whether an attempt may have sent something of it: any but one that held it for approval instead."""
    return any(each.state != "held" for each in delivery.attempts)


def _unanswered(delivery: ShownDelivery) -> str:
    """What a delivery that is over without an answer sent: perhaps some when it was tried, else nothing, and why."""
    if _was_tried(delivery):
        return MAY_HAVE_SENT.format(state=delivery.state)
    is_rejected = delivery.state == "skipped" and delivery.decision == "rejected"
    return REJECTED if is_rejected else NEVER_SENT.format(state=delivery.state)


def _no_answer(delivery: ShownDelivery, asked: AnswersAsked, page: AnswersPage) -> str:
    """What the page says when it shows no answer."""
    if page.next is not None:
        return NONE_SO_FAR
    if asked != AnswersAsked():
        return NO_MATCH
    if not _is_over_unanswered(delivery):
        return NO_ANSWER
    return NO_ANSWER_KEPT if _was_tried(delivery) else NOTHING_ANSWERED


def _no_change(delivery: ShownDelivery, asked: AnswersAsked, page: AnswersPage) -> str:
    """What the page says when it shows nothing that was sent."""
    if page.next is not None:
        return NONE_SO_FAR
    if page.answers or asked != AnswersAsked():
        return NO_CHANGE
    counts = delivery.counts
    if counts.applied + counts.already_current + counts.refused:
        return NOT_KEPT
    return _unanswered(delivery) if _is_over_unanswered(delivery) else NOTHING_SENT


def _sent_note(delivery: ShownDelivery, page: AnswersPage) -> str:
    """What stands above what was sent: what it is beside, or that its values are not for the reader."""
    if not page.sees_values:
        return HIDDEN_NOTE
    return f"{SENT_NOTE} {APPROVED_NOTE}" if delivery.decision == "approved" else SENT_NOTE


def _left_out(left_out: LeftOut | None) -> LeftOutShown | None:
    """The records a replacement of the slice removed by leaving them out."""
    if left_out is None:
        return None
    if left_out.count is None:
        return LeftOutShown(LEFT_OUT_UNKNOWN, ())
    count = left_out.count
    says = f"Replacing the slice also removed {count:,} record{'' if count == 1 else 's'} the delivery left out"
    more = "." if left_out.are_all else "; the first of them are here, and a look for a record's key finds any other."
    return LeftOutShown(says + more, tuple(change_line(each, is_sent=True) for each in left_out.changes))


def delivery_view(
    who: Who, delivery: ShownDelivery, page: AnswersPage, asked: AnswersAsked, alert: str | None
) -> DeliveryView:
    """The delivery's page for `who`, its answers as `asked`, with a refusal's text if any."""
    path, placed = delivery_path(delivery.id), slice_link(delivery.dataset, delivery.partition_id, delivery.slice)
    route = Link(delivery.route, route_path(delivery.route) if delivery.is_route_in_code else "")
    heading = f"Delivery of {delivery.slice}"
    following = None if page.next is None else replace(asked, after=page.next)
    undo = _undo_forms(delivery)
    return DeliveryView(
        shell=shell(
            who,
            current=ROUTES_PATH,
            heading=heading,
            path=path,
            crumbs=(Link("Routes", ROUTES_PATH), *((route,) if route.href else ()), Link(heading, path)),
            fields=asked.fields,
        ),
        state=TRIED_AGAIN if delivery.retrying else delivery.state,
        detail=_detail(delivery),
        route=route,
        slice=placed,
        version=_version_link(delivery, placed),
        kind=state_words(delivery.kind),
        made_at=when(delivery.made_at),
        others=_others(delivery),
        retry=_retry_form(who, delivery),
        skip=_skip_form(delivery),
        skip_warning=SKIP_WARNING if delivery.retrying is not None else None,
        supersede=_supersede_form(delivery),
        no_later=NO_LATER if delivery.state == "failed" and not delivery.later else None,
        undo_again=None if undo is None else undo[0],
        give_up_undo=None if undo is None else undo[1],
        give_up_warning=None if undo is None else GIVE_UP_WARNING,
        counts=_counts(delivery),
        attempts=tuple(_attempt_line(each) for each in delivery.attempts),
        outcomes=choices("any outcome", OUTCOMES, asked.outcome),
        key=asked.key,
        answers=tuple(
            AnswerLine(
                each.key,
                _OPS[each.op],
                state_words(each.outcome),
                each.outcome,
                each.destination_id or "",
                each.reason or "",
            )
            for each in page.answers
        ),
        no_answer=_no_answer(delivery, asked, page),
        sent_note=_sent_note(delivery, page),
        changes=tuple(change_line(each, is_sent=True) for each in page.changes),
        no_change=_no_change(delivery, asked, page),
        left_out=_left_out(page.left_out),
        more=None if following is None else Link("More answers", address(path, following.fields)),
        first=Link("First answers", address(path, replace(asked, after="").fields)) if asked.after else None,
        alert=alert,
        not_tried=NEVER_TRIED if delivery.state in _NO_LONGER_SENT else NOT_TRIED,
    )
