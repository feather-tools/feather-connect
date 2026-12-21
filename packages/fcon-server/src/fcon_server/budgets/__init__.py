"""Call budgets (R6.5, R6.12, R13.10; call-budgets, ADR 0047): named limits on calls, shared by every flow, route and worker.

An operator sets a budget's limits (`limits`); the supervisor takes blocks of calls against
every window at once and gives the unused calls back (`blocks`); a task that can't get its block
is parked until a window frees, and woken with the budget's other waiters (`waits`). The window
rows are written here alone, without an audit record.
"""
