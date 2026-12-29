"""The dashboard's Data pages: datasets, slices, versions, two compared, one record, and a dataset's settings (#175).

The routes read through `fcon_server.data`'s `browsing`, `comparing` and `history`, for anyone
signed in (dashboard-pages, design decision 1), build the view (`fcon_server.data_views`) and
render its template. An address that names nothing answers 404; two versions that can't be
compared, or a key the dataset never had, the page asked from with the reason in words. A setting
is changed as on a flow's page (`fcon_server.setting_forms`). A dataset's page shows its triggers
too (#207), from its settings in force and its flows' (`fcon_server.trigger_views`).
"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from fcon_server import data_views as views
from fcon_server.catalog.in_force import shown_settings
from fcon_server.catalog.known_settings import Kind
from fcon_server.data.browsing import DatasetHead, datasets_page, slices_page, versions_page
from fcon_server.data.comparing import Asked as Pair
from fcon_server.data.comparing import Change, NoSuchVersionError, compare
from fcon_server.data.history import NoSuchRecordError, follow_record, place_of
from fcon_server.pages import render
from fcon_server.run_pages import caller_of, only_plain_names, store_of, who_of
from fcon_server.run_views import AFTER_FIELD, BEFORE_FIELD, DATA_PATH, address
from fcon_server.setting_forms import Pressed, answer_change, shown, write_setting
from fcon_server.setting_views import CHANGED_FIELD, CLEAR_CHANGE, EDIT_FIELD, Asked, words_of
from fcon_server.syncing.form import takes_syncs
from fcon_server.trigger_views import TriggerLine, trigger_lines
from fcon_server.users.rights import Action

DATASET_PATH = DATA_PATH + "/{name}"
SLICE_PATH = DATASET_PATH + "/slices/{slice_id}"
TWO_VERSIONS = "Type the numbers of two different versions, such as 1 and 2; 0 is before the first."
A_KEY = "Type the key of a record."
_ONLY: dict[str, Change] = {each: each for each in views.CHANGES}
_LONGEST_NUMBER = 18  # digits, as the database's own whole numbers hold


def _query(request: Request, name: str) -> str:
    """A field of the address's query, or "" when it is not there."""
    return request.query_params.get(name, "")


def _start(request: Request) -> str | None:
    """The name or key the page starts after; None for the first page, or for one the database can hold no text of."""
    after = _query(request, AFTER_FIELD)
    return after if after and "\0" not in after else None


def _id(text: str) -> UUID | None:
    """The id an address gives, or None when it is not one."""
    try:
        return UUID(text)
    except ValueError:
        return None


def _slice_id(text: str) -> UUID:
    """The slice an address names; answers 404 for what is no id."""
    found = _id(text)
    if found is None:
        raise HTTPException(404)
    return found


def _number(text: str) -> int | None:
    """The version an address gives, or None when it is no number."""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= _LONGEST_NUMBER else None


def may_sync(request: Request, name: str) -> bool:
    """Whether the signed-in user may sync the dataset's records by id, and the dataset can be: the Sync by ID tab."""
    who = who_of(request)
    return who.may(Action.SYNC_RECORDS) and takes_syncs(store_of(request), caller_of(request), name)


def _triggers(request: Request, head: DatasetHead) -> tuple[TriggerLine, ...]:
    """The dataset's Triggers table, from its settings in force and those of each flow that reads it."""
    store, caller = store_of(request), caller_of(request)
    dataset = shown_settings(store, caller, head.name, Kind.DATASET)
    flows = [shown_settings(store, caller, flow, Kind.FLOW) for flow in head.flows]
    return trigger_lines(who_of(request), head, dataset, flows)


def _dataset_page(request: Request, name: str, alert: str | None = None, status_code: int = 200) -> Response:
    """A page of the dataset's slices and its triggers, with a refusal's text if any."""
    after = _id(_query(request, AFTER_FIELD))
    page = slices_page(store_of(request), caller_of(request), name, after)
    triggers = _triggers(request, page.dataset)
    view = views.dataset_view(who_of(request), page, after, alert, may_sync=may_sync(request, name), triggers=triggers)
    return render("dataset.html", view, status_code, request=request)


def _slice_page(
    request: Request, name: str, slice_id: UUID, alert: str | None = None, status_code: int = 200
) -> Response:
    """A page of the slice's versions, with a refusal's text if any."""
    before = _number(_query(request, BEFORE_FIELD))
    page = versions_page(store_of(request), caller_of(request), name, slice_id, before)
    view = views.slice_view(who_of(request), page, before, alert)
    return render("slice.html", view, status_code, request=request)


def _compare_page(request: Request, name: str, slice_id: UUID) -> Response:
    """The two versions the address gives compared, the lower first; or the slice's page saying what is wrong with them."""
    first, second = (_number(_query(request, each)) for each in (views.FROM_FIELD, views.TO_FIELD))
    if first is None or second is None or first == second:
        return _slice_page(request, name, slice_id, TWO_VERSIONS, 400)
    only = _ONLY.get(_query(request, views.ONLY_FIELD))
    asked = Pair(min(first, second), max(first, second), _start(request), only)
    try:
        found = compare(store_of(request), caller_of(request), name, slice_id, asked)
    except NoSuchVersionError as refusal:
        return _slice_page(request, name, slice_id, f"This slice has no version {refusal.number}.", 404)
    return render("compare.html", views.compare_view(who_of(request), found), request=request)


def _record_page(request: Request, name: str) -> Response:
    """The record of the key the address gives; or the dataset's page saying that it has none."""
    key, start = _query(request, views.KEY_FIELD), _query(request, views.START_FIELD)
    if not key:
        return _dataset_page(request, name, A_KEY, 400)
    place = place_of(start)
    try:
        found = follow_record(store_of(request), caller_of(request), name, key, place)
    except NoSuchRecordError:
        return _dataset_page(request, name, f"{name} has no record {key}.", 404)
    view = views.record_view(who_of(request), found, "" if place is None else place.text())
    return render("record.html", view, request=request)


def _settings_page(
    request: Request, name: str, asked: Asked, alert: str | None = None, status_code: int = 200
) -> Response:
    """The dataset's settings as `asked`, with a refusal's text if any."""
    entry = shown_settings(store_of(request), caller_of(request), name, Kind.DATASET)
    view = views.dataset_settings_view(who_of(request), entry, asked, alert, may_sync=may_sync(request, name))
    return render("dataset_settings.html", view, status_code, request=request)


def _setting_changed(request: Request, name: str, setting: str, pressed: Pressed) -> Response:
    """Changes a setting; answers a redirect to the dataset's settings, or that page with the refusal."""
    if setting not in views.EDITABLE:
        raise HTTPException(404)

    def refused(text: str, status: int) -> Response:
        """The settings as they are now, answering the refusal."""
        return _settings_page(request, name, Asked(), text, status)

    def reopened(text: str, status: int) -> Response:
        """The settings with the form open again and the value typed still in it."""
        asked = Asked(edit=setting, typed=pressed.value, version=pressed.version)
        return _settings_page(request, name, asked, text, status)

    return answer_change(
        lambda: write_setting(request, Kind.DATASET, name, setting, pressed),
        words_of(setting),
        address(views.settings_path(name), ((CHANGED_FIELD, setting),)),
        refused,
        refused if pressed.value is None else reopened,
    )


def router() -> APIRouter:
    """The routes of the Data pages."""
    routes = APIRouter(dependencies=[Depends(only_plain_names)])

    @routes.get(DATA_PATH)
    def data_page(request: Request) -> Response:
        """The datasets, by name."""

        def work() -> Response:
            """The page after the name the address gives."""
            after = _start(request)
            page = datasets_page(store_of(request), caller_of(request), after)
            return render("data.html", views.datasets_view(who_of(request), page, after), request=request)

        return shown(work)

    @routes.get(DATASET_PATH)
    def dataset_page(request: Request, name: str) -> Response:
        """A dataset: what reads and sends it, and its slices."""
        return shown(lambda: _dataset_page(request, name))

    @routes.get(DATASET_PATH + "/record")
    def record_page(request: Request, name: str) -> Response:
        """One record followed by its key."""
        return shown(lambda: _record_page(request, name))

    @routes.get(DATASET_PATH + "/settings")
    def settings_page(request: Request, name: str) -> Response:
        """The dataset's settings in force and their sources, with the form the address opens."""
        asked = Asked(edit=_query(request, EDIT_FIELD), changed=_query(request, CHANGED_FIELD))
        return shown(lambda: _settings_page(request, name, asked))

    @routes.post(DATASET_PATH + "/settings/{setting}")
    def setting_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        setting: str,
        version: Annotated[int, Form()],
        change: Annotated[Literal["set", "clear"], Form()],
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Sets the setting to the value typed, or clears the operator's value."""
        new = None if change == CLEAR_CHANGE else value
        return _setting_changed(request, name, setting, Pressed(new, version, reason))

    @routes.get(SLICE_PATH)
    def slice_page(request: Request, name: str, slice_id: str) -> Response:
        """A slice: its versions, and what came of each."""
        return shown(lambda: _slice_page(request, name, _slice_id(slice_id)))

    @routes.get(SLICE_PATH + "/compare")
    def compare_page(request: Request, name: str, slice_id: str) -> Response:
        """Two versions of a slice compared."""
        return shown(lambda: _compare_page(request, name, _slice_id(slice_id)))

    return routes
