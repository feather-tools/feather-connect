"""The control page's tabs, and the page's addresses that keep each system's tab (design decision 4).

Each system's card has a tab per kind of entry it holds or is sent, then Received (the calls it
answered), Sent (the events it pushed), Flaky (its failure scenarios) and API (the calls a program
can make). Which tab each card shows is in the page's address, one query parameter per system
(`/?erp-1=prices&pos-1=flaky`), carried through each form's post and its redirect. Only the names
of running systems and of their tabs are read from an address; anything else is left out, so an
address built from one never leads elsewhere (design.md, Threats: no open redirect).
"""

from collections.abc import Iterable, Mapping
from urllib.parse import urlencode

from fcon_simulator.system import PAGE_TABS, SimulatedSystem

RECEIVED, SENT, FLAKY, API = PAGE_TABS
PAGE_TAB_LABELS = {RECEIVED: "Received", SENT: "Sent", FLAKY: "Flaky", API: "API"}
EDIT = "edit"  # the query parameter naming the row open for editing (views.Editing)

type Selection = dict[str, str]  # a system's name -> the tab its card shows, when not its first


def tab_names(system: SimulatedSystem) -> tuple[str, ...]:
    """A system's tabs, in the order the card shows them: its kinds of entry, then the page's own."""
    return (*(kind.name for kind in (*system.serves, *system.receives)), *PAGE_TABS)


def tab_label(system: SimulatedSystem, tab: str) -> str:
    """What a tab reads: its kind's label, or the page's own tab's."""
    for kind in (*system.serves, *system.receives):
        if kind.name == tab:
            return kind.label
    return PAGE_TAB_LABELS[tab]


def first_tab(system: SimulatedSystem) -> str:
    """The tab a card shows when the address names none: its first."""
    return tab_names(system)[0]


def selection(query: Mapping[str, str], systems: Iterable[SimulatedSystem]) -> Selection:
    """The tabs an address's `query` selects, by system: only running systems' names and their own tabs."""
    selected: Selection = {}
    for system in systems:
        tab = query.get(system.name)
        if tab is not None and tab in tab_names(system):
            selected[system.name] = tab
    return selected


def query_text(selected: Selection, edit: str | None = None) -> str:
    """The query of a page address with `selected` tabs (and the row `edit` names), "?" and all; "" for none."""
    pairs = list(selected.items())
    if edit is not None:
        pairs.append((EDIT, edit))
    return "?" + urlencode(pairs) if pairs else ""


def page_address(selected: Selection, edit: str | None = None) -> str:
    """The control page's address with `selected` tabs, and the row `edit` names open."""
    return "/" + query_text(selected, edit)
