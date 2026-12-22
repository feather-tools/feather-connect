"""Steps of the host-isolation capability: a machine's pool of host users, the isolation check,
a worker refusing to start or started unisolated, how the list of workers says each runs its
package hosts, the audit record, the dashboard's warning, and a read that uses too much memory
(pages/host_isolation.py, pages/workers.py).
"""

import parse
from behave import given, register_type, then, when

from pages.host_isolation import DEVELOPMENT, ISOLATED, UNISOLATED
from pages.workers import DEFAULT_VERSION, TOO_MUCH_MEMORY, package_of


@parse.with_pattern(r'[^"]+')
def _named(text):
    """A quoted value: any text without a quote (as steps/running_work_steps.py has it; this file loads first)."""
    return text


register_type(Named=_named)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _isolation(context):
    """The scenario's host isolation page object."""
    return context.host_isolation


# -- Given -----------------------------------------------------------------


@given("a machine with a pool of host users that does not let the worker switch to them")
def step_pool_not_switchable(context):
    _isolation(context).pool_not_switchable()


@given("a machine with a pool of {size:d} host users")
def step_pool_of(context, size):
    _isolation(context).pool_of(size)


@given("a developer's machine, with no pool of host users")
def step_developers_machine(context):
    _isolation(context).developers_machine()


@given("a worker runs its package hosts unisolated on purpose")
def step_worker_unisolated(context):
    _isolation(context).worker_running_unisolated()


@given('the read of the dataset "{dataset:Named}" uses more memory than a host may')
def step_read_too_much_memory(context, dataset):
    workers = context.workers
    workers.small_host_memory()
    workers.switch(dataset, TOO_MUCH_MEMORY)
    _ok(workers.ensure_in_catalog(package_of(dataset), DEFAULT_VERSION))
    workers.queue_read(dataset, DEFAULT_VERSION)


# -- When ------------------------------------------------------------------


@when("the operator runs the isolation check there")
def step_run_check(context):
    _isolation(context).run_check()


@when("the operator starts a worker there")
@when("the developer starts a worker")
def step_start_worker_there(context):
    _isolation(context).start_worker()


@when("the operator starts a worker there that runs {tasks:d} tasks at once")
def step_start_worker_tasks(context, tasks):
    _isolation(context).start_worker(tasks=tasks)


@when("the operator starts a worker there with its hosts unisolated on purpose")
def step_start_worker_unisolated(context):
    _isolation(context).start_worker(unisolated=True)


@when("the operator opens the overview")
def step_operator_opens_overview(context):
    _isolation(context).open_overview()


# -- Then ------------------------------------------------------------------


@then("the check says package hosts can't run isolated on this machine, naming the step that failed")
def step_check_refuses(context):
    _ok(_isolation(context).check_says_not_isolated())


@then("the check says how to run the worker with its hosts unisolated on purpose")
def step_check_way_out(context):
    _ok(_isolation(context).check_says_way_out())


@then("the worker refuses to start, naming the step that failed")
def step_worker_refuses(context):
    _ok(_isolation(context).refused_naming_step())


@then("the worker says how to run its hosts unisolated on purpose")
def step_worker_way_out(context):
    _ok(_isolation(context).says_way_out())


@then("the worker refuses to start, saying it can run at most {most:d} tasks at once")
def step_worker_refuses_tasks(context, most):
    _ok(_isolation(context).refused_for_tasks(most))


@then("the list of workers shows one worker running its package hosts isolated")
def step_listed_isolated(context):
    _ok(_isolation(context).listed_running_hosts(ISOLATED))


@then("the list of workers shows the worker running its package hosts unisolated")
def step_listed_unisolated(context):
    _ok(_isolation(context).listed_running_hosts(UNISOLATED))


@then("the list of workers shows the worker running its package hosts as on a developer's machine")
def step_listed_development(context):
    _ok(_isolation(context).listed_running_hosts(DEVELOPMENT))


@then("the audit log records that the worker started with its package hosts unisolated")
def step_audited_unisolated(context):
    _ok(_isolation(context).audited_unisolated())


@then("the page warns that package code is not isolated and can read the worker's database password")
def step_page_warns(context):
    _ok(_isolation(context).page_warns())


@then('the read of "{dataset:Named}" is stopped for running out of memory, to be tried again later')
def step_stopped_for_memory(context, dataset):
    _ok(context.workers.stopped_for_memory(context.workers.last_read(dataset)))


@then("the worker is still running")
def step_worker_still_running(context):
    assert context.workers.is_running(), "the worker ended:\n%s" % context.workers.output()
