"""What a dataset's Triggers table prints (several-triggers, issue 207, mockup B).

One line per way changes reach the dataset: the poll on its flow's schedule, the webhook, the full
comparison on the dataset's own schedule; or, for a dataset of today with one trigger, the one line
of its kind. Each schedule says where it comes from, and leads a role that may change settings to
the page where it is changed.
"""

from uuid import uuid4

from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import EntrySettings, InForce, Layer
from fcon_server.data.browsing import DatasetHead
from fcon_server.run_views import Link, Who
from fcon_server.trigger_views import TriggerLine, trigger_lines

OPERATOR = Who("staging", "olive", "operator")
VIEWER = Who("staging", "vera", "viewer")
DATASET, FLOW = "shop.orders", "shop.orders-sync"
CODE_SCHEDULE = InForce("schedule", "every 1m", Layer.CODE)
NIGHTLY = InForce("full-comparison-schedule", "0 2 * * *", Layer.CODE)


def a_head(change_kind: str | None = "cursor", *, pushes: bool = False, compares: bool = False) -> DatasetHead:
    return DatasetHead(
        uuid4(), DATASET, [FLOW], None, [], "order_id", change_kind=change_kind, pushes=pushes, compares=compares
    )


def a_dataset(comparison: InForce = NIGHTLY, *, is_in_code: bool = True) -> EntrySettings:
    return EntrySettings(DATASET, Kind.DATASET, "shop", "1.0", is_in_code, (comparison,))


def a_flow(schedule: InForce = CODE_SCHEDULE, name: str = FLOW, slices: tuple[InForce, ...] = ()) -> EntrySettings:
    return EntrySettings(name, Kind.FLOW, "shop", "1.0", True, (schedule,), slices)


def lines(
    head: DatasetHead, *, who: Who = VIEWER, dataset: EntrySettings | None = None, flows: tuple[EntrySettings, ...] = ()
) -> tuple[TriggerLine, ...]:
    return trigger_lines(who, head, dataset or a_dataset(), flows or (a_flow(),))


def the_line(shown: tuple[TriggerLine, ...], trigger: str) -> TriggerLine:
    [found] = [each for each in shown if each.trigger == trigger]
    return found


def test_a_polled_dataset_with_webhooks_and_a_comparison_shows_its_three_triggers():
    shown = lines(a_head(pushes=True, compares=True))

    assert [each.trigger for each in shown] == ["Poll", "Webhook", "Full comparison"]


def test_the_poll_shows_its_flows_schedule_from_the_flows_code():
    poll = the_line(lines(a_head()), "Poll")

    assert (poll.schedule, poll.set_by) == ("every 1m", "the flow's code")


def test_a_poll_on_an_operators_schedule_says_so():
    operators = InForce("schedule", "every 5m", Layer.OPERATOR, below=CODE_SCHEDULE)

    poll = the_line(lines(a_head(), flows=(a_flow(operators),)), "Poll")

    assert (poll.schedule, poll.set_by) == ("every 5m", "an operator")


def test_a_flow_with_no_schedule_shows_its_poll_off():
    unscheduled = InForce("schedule", "none", Layer.DEFAULT)

    assert the_line(lines(a_head(), flows=(a_flow(unscheduled),)), "Poll").schedule == "Off"


def test_a_flow_whose_table_rows_each_have_a_schedule_says_so():
    rows = (InForce("schedule (1)", "every 1m", Layer.CODE), InForce("schedule (2)", "every 5m", Layer.CODE))

    poll = the_line(lines(a_head(), flows=(a_flow(slices=rows),)), "Poll")

    assert poll.schedule == "one per row of its table"


def test_the_full_comparison_shows_the_datasets_schedule_from_its_code():
    comparison = the_line(lines(a_head(compares=True)), "Full comparison")

    assert (comparison.schedule, comparison.set_by) == ("0 2 * * *", "the dataset's code")


def test_a_comparison_moved_by_an_operator_says_so():
    moved = InForce("full-comparison-schedule", "0 3 * * *", Layer.OPERATOR, below=NIGHTLY)

    comparison = the_line(lines(a_head(compares=True), dataset=a_dataset(moved)), "Full comparison")

    assert (comparison.schedule, comparison.set_by) == ("0 3 * * *", "an operator")


def test_a_comparison_switched_off_shows_off():
    switched_off = InForce("full-comparison-schedule", "none", Layer.OPERATOR, below=NIGHTLY)

    comparison = the_line(lines(a_head(compares=True), dataset=a_dataset(switched_off)), "Full comparison")

    assert (comparison.schedule, comparison.set_by) == ("Off", "an operator")


def test_the_webhook_comes_when_the_source_sends_one_as_the_datasets_code_says():
    webhook = the_line(lines(a_head(pushes=True), who=OPERATOR), "Webhook")

    assert webhook == TriggerLine("Webhook", "when the source sends one", "the dataset's code", None)


def test_a_polled_dataset_of_today_shows_its_poll_alone():
    assert [each.trigger for each in lines(a_head())] == ["Poll"]


def test_a_pushed_dataset_shows_its_events_with_the_flows_schedule_as_their_full_comparison():
    shown = lines(a_head("events"))

    assert shown == (
        TriggerLine("Events", "when the source sends one; full comparison every 1m", "the flow's code", None),
    )


def test_a_pushed_dataset_whose_flow_has_no_schedule_has_no_full_comparison():
    unscheduled = InForce("schedule", "none", Layer.DEFAULT)

    [events] = lines(a_head("events"), flows=(a_flow(unscheduled),))

    assert events.schedule == "when the source sends one; no full comparison"


def test_a_dataset_read_in_full_shows_its_full_comparison_on_its_flows_schedule():
    shown = lines(a_head("full"))

    assert shown == (TriggerLine("Full comparison", "every 1m", "the flow's code", None),)


def test_a_dataset_read_by_two_flows_names_each_flows_poll():
    flows = (a_flow(name="shop.orders-sync"), a_flow(name="shop.orders-late"))

    shown = lines(a_head(), flows=flows)

    assert [each.trigger for each in shown] == ["Poll by shop.orders-sync", "Poll by shop.orders-late"]


def test_a_dataset_no_flow_reads_shows_only_its_own_triggers():
    shown = trigger_lines(VIEWER, a_head(pushes=True, compares=True), a_dataset(), ())

    assert [each.trigger for each in shown] == ["Webhook", "Full comparison"]


# -- the links to change a schedule ---------------------------------------------------------------


def test_an_operator_changes_the_polls_schedule_on_its_flows_page():
    poll = the_line(lines(a_head(), who=OPERATOR), "Poll")

    assert poll.change == Link("Change", "/flows/shop.orders-sync?edit=schedule")


def test_an_operator_changes_the_comparisons_schedule_on_the_datasets_settings():
    comparison = the_line(lines(a_head(compares=True), who=OPERATOR), "Full comparison")

    assert comparison.change == Link("Change", "/data/shop.orders/settings?edit=full-comparison-schedule")


def test_an_operator_changes_a_pushed_datasets_comparison_on_its_flows_page():
    [events] = lines(a_head("events"), who=OPERATOR)

    assert events.change == Link("Change", "/flows/shop.orders-sync?edit=schedule")


def test_a_viewer_has_no_link_to_change_a_schedule():
    shown = lines(a_head(pushes=True, compares=True), who=VIEWER)

    assert [each.change for each in shown] == [None, None, None]


def test_a_dataset_no_longer_in_the_code_has_no_link_to_change_its_comparison():
    shown = lines(a_head(compares=True), who=OPERATOR, dataset=a_dataset(is_in_code=False))

    assert the_line(shown, "Full comparison").change is None
