"""The call budgets as the page shows them (R7.7; dashboard-pages): their use now, who uses each, and the work waiting for it.

The list and its counts are `fcon budgets`' own (`fcon_server.budgets.limits`); here each budget
gains the datasets and routes whose definitions name it, the connections those reach their systems
through, and how many tasks wait for it.
"""

from dataclasses import dataclass

from fcon_server.budgets.limits import ListedBudget, list_budgets
from fcon_server.connections.named import connection_of, uses
from fcon_server.dashboard.in_code import entries_in_code
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller


@dataclass(frozen=True)
class User:
    """A dataset or route that names a budget."""

    kind: str
    name: str


@dataclass(frozen=True)
class BudgetShown:
    """A budget with its limits and use, the datasets and routes that name it, their connections, and the tasks waiting for it."""

    budget: ListedBudget
    users: tuple[User, ...]
    connections: tuple[str, ...]
    tasks_waiting: int


@dataclass(frozen=True)
class _Waiting:
    """How many tasks wait for a budget."""

    budget: str
    count: int


_WAITING = """
    SELECT waits_for_budget AS budget, count(*) AS count FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND state = 'waiting' AND waits_for_budget IS NOT NULL
    GROUP BY waits_for_budget
"""


def budgets_shown(store: Store, caller: Caller) -> list[BudgetShown]:
    """Every budget by name, as `fcon budgets` lists them, for anyone who may see settings."""
    listed = list_budgets(store, caller)
    with store.transaction(caller.context) as tx:
        entries = [each for each in entries_in_code(tx) if each.definition.get("budget") is not None]
        waiting = {row.budget: row.count for row in tx.fetch_all(_Waiting, _WAITING)}
    shown: list[BudgetShown] = []
    for budget in listed:
        users = [each for each in entries if each.definition["budget"] == budget.name]
        reached = {connection_of(use.definition) for each in users for use in uses(each.name, each.definition)}
        connections = tuple(sorted(each for each in reached if each is not None))
        named = tuple(User(each.kind, each.name) for each in users)
        shown.append(BudgetShown(budget, named, connections, waiting.get(budget.name, 0)))
    return shown
