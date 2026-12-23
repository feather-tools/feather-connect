"""Steps of the dashboard's Workers page (running-work): the workers, and the versions no worker hosts
(pages/workers_page.py), on the scenario's own dashboard, where its workers run (pages/workers.py).

The workers and the waiting reads are the steps of running_work_steps.py, which registers Quoted (a quoted
value without a quote); who is signed in, of connection_pages_steps.py."""

from behave import then, when

HALF_A_MINUTE_S = 30


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


@when("the viewer opens the Workers page")
def step_open_workers(context):
    context.workers_page.open()


@then('it shows one running worker hosting "{package:Quoted}" version "{version:Quoted}", heard from within the last '
      "half minute")  # fmt: skip
def step_shows_one_running(context, package, version):
    _ok(context.workers_page.shows_one_running_problem(context.workers.worker_id, package, version, HALF_A_MINUTE_S))


@then('the page says no worker hosts "{package:Quoted}" version "{version:Quoted}", which waiting work needs')
def step_page_says_unhosted(context, package, version):
    _ok(context.workers_page.says_unhosted_problem(package, version))


@then("the list of workers says the same")
def step_list_says_the_same(context):
    _ok(context.workers_page.same_words_problem(context.workers.printed()))
