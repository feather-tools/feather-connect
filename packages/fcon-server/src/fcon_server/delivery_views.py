"""What a delivery's page prints: where it went, its counts, its attempts, the destination's answers and what was sent (dashboard-pages, #174, #188).

`delivery_view` takes what `fcon_server.delivery.one_delivery` read and gives a frozen dataclass of
texts, addresses and forms, so the template only prints. What was sent is told as a hold tells
what would be (`change_views`), with nothing to decide. A failed
delivery whose task failed too has Retry: its task belongs to no run, so it has no page of its own.
"""

from dataclasses import dataclass, replace
from typing import get_args

from fcon_server.change_views import ChangeLine, change_line
from fcon_server.delivery.one_delivery import AnswersPage, Attempt, Other, ShownDelivery
from fcon_server.delivery.recording import Outcome
from fcon_server.route_views import choices, delivery_path, route_path, slice_link, state_words
from fcon_server.run_views import (
    AFTER_FIELD,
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

OUTCOME_FIELD, KEY_FIELD, TASK_FIELD = "outcome", "key", "task"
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
class DeliveryView:
    """A delivery's page."""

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
    counts: tuple[CountShown, ...]
    attempts: tuple[AttemptLine, ...]
    outcomes: tuple[Choice, ...]
    key: str
    answers: tuple[AnswerLine, ...]
    no_answer: str
    sent_note: str
    changes: tuple[ChangeLine, ...]
    no_change: str
    more: Link | None
    first: Link | None
    alert: str | None
    not_sent_yet: str = "Not tried yet."


NO_ANSWER = "No answer yet, or its answers are no longer kept."
NO_MATCH = "No answer matches."
SENT_NOTE = (
    "The records answered above: open one for what was sent, beside its source's record then and what was there before."
)
HIDDEN_NOTE = "What was sent is shown only to people who may see personal data. Here is each record's key and what was done with it."
NOTHING_SENT = "Nothing has been sent yet."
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
    """The other deliveries this one names, each under what it is to it."""
    named: tuple[tuple[str, Other | None], ...] = (
        ("Waits behind", delivery.waits_behind),
        ("Superseded by", delivery.superseded_by),
        ("Sends again", delivery.replay_of),
    )
    return tuple(
        (what, Link("a delivery" if each.version is None else f"version {each.version}", delivery_path(each.id)))
        for what, each in named
        if each is not None
    )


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


def _detail(delivery: ShownDelivery) -> str | None:
    """Why the delivery stands as it does, or that a failed one whose task is open is to be tried again."""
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


def _no_answer(asked: AnswersAsked, page: AnswersPage) -> str:
    """What the page says when it shows no answer."""
    if page.next is not None:
        return NONE_SO_FAR
    return NO_ANSWER if asked == AnswersAsked() else NO_MATCH


def _no_change(delivery: ShownDelivery, asked: AnswersAsked, page: AnswersPage) -> str:
    """What the page says when it shows nothing that was sent."""
    if page.next is not None:
        return NONE_SO_FAR
    if page.answers or asked != AnswersAsked():
        return NO_CHANGE
    counts = delivery.counts
    return NOT_KEPT if counts.applied + counts.already_current + counts.refused else NOTHING_SENT


def delivery_view(
    who: Who, delivery: ShownDelivery, page: AnswersPage, asked: AnswersAsked, alert: str | None
) -> DeliveryView:
    """The delivery's page for `who`, its answers as `asked`, with a refusal's text if any."""
    path, placed = delivery_path(delivery.id), slice_link(delivery.dataset, delivery.partition_id, delivery.slice)
    route = Link(delivery.route, route_path(delivery.route) if delivery.is_route_in_code else "")
    heading = f"Delivery of {delivery.slice}"
    following = None if page.next is None else replace(asked, after=page.next)
    return DeliveryView(
        shell=shell(
            who,
            current=ROUTES_PATH,
            heading=heading,
            path=path,
            crumbs=(Link("Routes", ROUTES_PATH), *((route,) if route.href else ()), Link(heading, path)),
            fields=asked.fields,
        ),
        state=delivery.state,
        detail=_detail(delivery),
        route=route,
        slice=placed,
        version=_version_link(delivery, placed),
        kind=state_words(delivery.kind),
        made_at=when(delivery.made_at),
        others=_others(delivery),
        retry=_retry_form(who, delivery),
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
        no_answer=_no_answer(asked, page),
        sent_note=SENT_NOTE if page.sees_values else HIDDEN_NOTE,
        changes=tuple(change_line(each, is_sent=True) for each in page.changes),
        no_change=_no_change(delivery, asked, page),
        more=None if following is None else Link("More answers", address(path, following.fields)),
        first=Link("First answers", address(path, replace(asked, after="").fields)) if asked.after else None,
        alert=alert,
    )
