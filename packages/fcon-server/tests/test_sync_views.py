"""What the Sync by ID form prints (sync-by-id, design decision 5; issue 208).

Every route ticked on a form drawn anew, only those ticked on a form sent back, and the hints
beside the ids and the reason.
"""

from datetime import UTC, datetime
from uuid import uuid4

from fcon_server.data.browsing import DatasetHead
from fcon_server.run_views import Who
from fcon_server.sync_views import Typed, sync_form_view
from fcon_server.syncing.form import RouteToPush, SyncForm

WHO = Who("staging", "olive", "operator")
FORM = SyncForm(
    DatasetHead(uuid4(), "shop.orders", [], None, ["shop.crm", "shop.warehouse"], "order_id"),
    (RouteToPush("shop.crm", None), RouteToPush("shop.warehouse", datetime(2099, 1, 1, tzinfo=UTC))),
)


def test_a_form_drawn_anew_ticks_every_route():
    view = sync_form_view(WHO, FORM, Typed(uuid4()))

    assert [box.is_ticked for box in view.routes] == [True, True]


def test_a_form_sent_back_ticks_only_the_routes_ticked():
    view = sync_form_view(WHO, FORM, Typed(uuid4(), routes=("shop.warehouse",)))

    assert [(box.value, box.is_ticked) for box in view.routes] == [("shop.crm", False), ("shop.warehouse", True)]


def test_the_hints_say_how_many_ids_and_why_a_reason():
    view = sync_form_view(WHO, FORM, Typed(uuid4()))

    assert (view.ids_hint, view.reason_hint) == (
        "At most 100, one per line or separated by spaces or commas.",
        "Needed for a force push. It is kept in the audit log.",
    )
