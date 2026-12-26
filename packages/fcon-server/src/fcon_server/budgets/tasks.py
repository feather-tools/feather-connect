"""The budget a task counts its calls against, and the priority it takes them at (call-budgets, design decisions 1 and 4).

A read task and an event seal (a seal run in its package's host) count against the budget their
flow's dataset names; a deliver task against the one its route names; a plan or batch seal makes
no call. A read or seal takes its flow's `call-priority` in force; a deliver task its route's, else its
flow's. In force is the operator's value, else the code's, else the default, normal. Read from
each entry's current definition, as the claimed task's connection is. The task's trigger says whether
its calls are urgent work's (ADR 0056).
"""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from fcon_server.budgets.rules import Length, Priority, calls_per, smallest_allowance
from fcon_server.budgets.windows import read_limits
from fcon_server.engine.triggers import URGENT, Trigger
from fcon_server.store.transaction import Transaction

LOGGER = "fcon.budgets"  # the budget service's logger, which its lines in a task's log name too


@dataclass(frozen=True)
class TaskBudget:
    """The budget a task's calls count against, by name, the priority it takes them at, and whether as urgent work."""

    name: str
    priority: Priority
    is_urgent: bool = False


@dataclass(frozen=True)
class _Found:
    """The task's budget, if any, and its priority, as the query reads them."""

    name: str | None
    priority: Priority
    trigger: Trigger


# The definitions at the task's own version, which its code runs, not the live one (adversarial round 2); the
# dataset by its name at that version, which a later version may have renamed (round 3).
_TASK_BUDGET = """
    SELECT
        CASE
            WHEN task.kind = 'deliver' THEN route_code.definition ->> 'budget'
            WHEN task.kind = 'read' OR (task.kind = 'seal' AND task.is_hosted) THEN dataset_code.definition ->> 'budget'
        END AS name,
        coalesce(
            CASE WHEN task.kind = 'deliver'
                THEN coalesce(route_operator.value, route_code.definition -> 'settings' ->> 'call-priority') END,
            flow_operator.value, flow_code.definition -> 'settings' ->> 'call-priority', 'normal'
        ) AS priority,
        task.trigger
    FROM fcon.task AS task
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = %(tenant_id)s AND flow.id = task.flow_id
    JOIN fcon.package_version AS version
        ON version.tenant_id = %(tenant_id)s AND version.package = flow.package AND version.version = task.package_version
    LEFT JOIN fcon.catalog_definition AS flow_code
        ON flow_code.tenant_id = %(tenant_id)s AND flow_code.package_version_id = version.id
            AND flow_code.entry_id = flow.id
    LEFT JOIN fcon.operator_setting AS flow_operator
        ON flow_operator.tenant_id = %(tenant_id)s AND flow_operator.entry_id = flow.id
            AND flow_operator.setting = 'call-priority' AND flow_operator.value IS NOT NULL
    LEFT JOIN (
        fcon.catalog_definition AS dataset_code
        JOIN fcon.catalog_entry AS dataset
            ON dataset.tenant_id = %(tenant_id)s AND dataset.id = dataset_code.entry_id AND dataset.kind = 'dataset'
    ) ON dataset_code.tenant_id = %(tenant_id)s AND dataset_code.package_version_id = version.id
        AND dataset_code.name = flow_code.definition ->> 'dataset'
    LEFT JOIN fcon.delivery AS delivery ON delivery.tenant_id = %(tenant_id)s AND delivery.id = task.delivery_id
    LEFT JOIN fcon.catalog_entry AS route ON route.tenant_id = %(tenant_id)s AND route.id = delivery.route_id
    LEFT JOIN fcon.catalog_definition AS route_code
        ON route_code.tenant_id = %(tenant_id)s AND route_code.package_version_id = version.id
            AND route_code.entry_id = route.id
    LEFT JOIN fcon.operator_setting AS route_operator
        ON route_operator.tenant_id = %(tenant_id)s AND route_operator.entry_id = route.id
            AND route_operator.setting = 'call-priority' AND route_operator.value IS NOT NULL
    WHERE task.tenant_id = %(tenant_id)s AND task.id = %(id)s
"""


def task_budget(tx: Transaction, task_id: UUID) -> TaskBudget | None:
    """The budget the task `task_id` counts its calls against, with its priority; None when its work names none."""
    found = tx.fetch_one(_Found, _TASK_BUDGET, {"id": task_id})
    if found is None or found.name is None:
        return None
    return TaskBudget(found.name, found.priority, found.trigger in URGENT)


@dataclass(frozen=True)
class BudgetWaits:
    """The task's waits for its budget in a row with no progress before them, and the end its last one waited for."""

    budget_waits_without_progress: int = 0
    budget_waited_until: datetime | None = None
    budget_cursors_seen: list[str] = field(default_factory=list[str])


_WAITS = """
    SELECT budget_waits_without_progress, budget_waited_until, budget_cursors_seen FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def budget_waits(tx: Transaction, task_id: UUID) -> BudgetWaits:
    """How many times in a row the task `task_id` waited for its budget with no progress before, and until when last (convention 19)."""
    found = tx.fetch_one(BudgetWaits, _WAITS, {"id": task_id})
    return BudgetWaits() if found is None else found


@dataclass(frozen=True)
class BatchLimit:
    """The most calls one batch of a task's work may plan, so it can finish in one window, and why."""

    budget: str
    calls: int
    window: Length

    @property
    def reason(self) -> str:
        """Why a batch was cut to it: "split to fit budget shop-api: 1,000 calls per hour"."""
        return f"split to fit budget {self.budget}: {calls_per(self.calls, self.window)}"


def batch_limit(tx: Transaction, task_id: UUID) -> BatchLimit | None:
    """The most calls one batch of the task `task_id` may plan; None when its work names no budget or nothing limits it.

    The fewest calls any limited window of its budget allows at its priority, after the reserved
    share (call-budgets, design decision 9). Read without locking: a batch is planned with it, and
    the take still checks every call.
    """
    found = task_budget(tx, task_id)
    if found is None:
        return None
    allowance = smallest_allowance(read_limits(tx, found.name), found.priority)
    if allowance is None:
        return None
    calls, window = allowance
    return BatchLimit(found.name, calls, window)
