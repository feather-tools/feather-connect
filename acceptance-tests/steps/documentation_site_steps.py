"""Steps of the documentation-site capability: the site built and read (pages/documentation.py), and its first
flow put into a developer's new project (pages/project_commands.py)."""

import re

from behave import given, then, when

from pages.documentation import Documentation, same_text

FLOW_FILE, TEST_FILE = "src/shop_flows/orders_sync.py", "tests/test_orders_sync.py"
FOLDER = "shop-flows"  # the page's `--package shop-flows`


def _ok(problem):
    assert problem is None, problem


def _names(text):
    """The names in quotes, in order."""
    return re.findall(r'"([^"]+)"', text)


@given("the documentation site is built")
def step_site_built(context):
    context.documentation = Documentation()
    context.documentation.build()


@when('the developer starts the flow "{flow}" in an empty folder, and puts in the code that the getting started page '
      "shows for it")  # fmt: skip
def step_follow_getting_started(context, flow):
    project = context.project_commands
    project.started_flow(FOLDER, flow)
    for file in (FLOW_FILE, TEST_FILE):
        made = project.folder / file
        assert made.is_file(), "`fcon new flow` made no %s, which the page names" % file
        made.write_text(context.documentation.shown_code(file), encoding="utf-8")


@then("the project's check passes")
def step_project_check_passes(context):
    answer = context.project_commands.fcon("check")
    assert answer.exit_code == 0 and "the check passes." in answer.out, answer


@then("the project's {count:d} tests pass")
def step_project_tests_pass(context, count):
    answer = context.project_commands.fcon("test")
    assert answer.exit_code == 0 and "the tests pass: %d tests." % count in answer.out, answer


@when('the reader looks up the command "{command}"')
def step_look_up_command(context, command):
    context.shown_help = context.documentation.shown_help(command)


@then('the page shows the help that "fcon {command}" itself prints')
def step_help_is_the_commands(context, command):
    answer = context.project_commands.fcon(*command.split(), "--help")
    assert same_text(context.shown_help, answer.out), "the page shows:\n%s\n%s" % (context.shown_help, answer)


@when("the reader looks up the Postgres connector")
def step_look_up_postgres(context):
    context.connector = "postgres"


@then("the page lists its streams {names}")
def step_lists_streams(context, names):
    assert context.documentation.listed(context.connector, "Streams") == _names(names)


@then("the page lists its operations {names}")
def step_lists_operations(context, names):
    assert context.documentation.listed(context.connector, "Operations") == _names(names)


@given("the getting started page links to a guide that isn't there")
def step_page_links_to_nothing(context):
    context.documentation = Documentation()
    context.documentation.link_to_nothing()


@when("a maintainer builds the documentation site")
def step_build_copy(context):
    context.documentation.build_copy()


@then("the build is refused, naming the getting started page and the link")
def step_build_refused(context):
    _ok(context.documentation.refusal_problem())
