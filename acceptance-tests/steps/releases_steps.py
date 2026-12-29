"""Steps of the releases capability, and of project-commands' and deployment's use of a release: a
release rehearsed on this machine (pages/release_rehearsal.py), a developer's project that uses it,
and the setup file an operator downloads (pages/standard_setup.py)."""

from behave import given, then, when

from pages import release_rehearsal as rr


def _ok(problem):
    assert problem is None, problem


def _rehearsal(context):
    return context.release_rehearsal


# -- releasing ---------------------------------------------------------------------


@given('the code\'s version is "{version:Code}"')
def step_code_version(context, version):
    _rehearsal(context).code_version(version)


@given('version "{version:Code}" is released')
@given('version "{version:Code}" of the product is released')
def step_released(context, version):
    _rehearsal(context).released(version)


@given('versions "{first:Code}" and "{second:Code}" are released')
@given('version "{first:Code}" and the trial version "{second:Code}" are released')
def step_two_released(context, first, second):
    _rehearsal(context).released(first, second)


@given('the change "{title:Code}" was merged before the tag "{tag:Code}"')
def step_merged_before(context, title, tag):
    _rehearsal(context).merge_before_tag(title, tag)


@given('the change "{title:Code}" was merged after it')
def step_merged_after(context, title):
    _rehearsal(context).merge(title)


@when('the maintainer releases it with the tag "{tag:Code}"')
def step_release_tag(context, tag):
    _rehearsal(context).release(tag)


@when('the maintainer releases other code with the tag "{tag:Code}"')
def step_release_other_code(context, tag):
    _rehearsal(context).other_code()
    _rehearsal(context).release(tag)


@when('the maintainer releases version "{version:Code}"')
def step_release_version(context, version):
    assert _rehearsal(context).release("v%s" % version), _rehearsal(context).refusal


@then("the release holds the flow library, the server, the command line, each built-in connector and each template, "
      'all at version "{version:Code}"')  # fmt: skip
def step_holds(context, version):
    _ok(_rehearsal(context).holds_problem(version))


@then('the release is refused, naming each package still at version "{version:Code}"')
def step_refused_naming(context, version):
    _ok(_rehearsal(context).refused_naming_problem(version))


@then("nothing is published")
def step_nothing_published(context):
    _ok(_rehearsal(context).nothing_published_problem())


@then('the release is refused, because "{version:Code}" is already published')
def step_refused_published(context, version):
    _ok(_rehearsal(context).refused_as_published_problem(version))


@then("the package index still gives the packages first released")
def step_index_unchanged(context):
    _ok(_rehearsal(context).index_unchanged_problem())


@then('its notes list "{title:Code}"')
def step_notes_list(context, title):
    _ok(_rehearsal(context).notes_problem(title, listed=True))


@then('they do not list "{title:Code}"')
def step_notes_leave_out(context, title):
    _ok(_rehearsal(context).notes_problem(title, listed=False))


# -- a developer's project ------------------------------------------------------------


@given('the project "{folder:Code}" asks for the flow library and the Postgres connector at version "{version:Code}"')
def step_asks_for_version(context, folder, version):
    _rehearsal(context).project_asks_for(
        folder, "%s==%s" % (rr.FLOW_LIBRARY, version), "%s==%s" % (rr.POSTGRES_CONNECTOR, version)
    )


@given('the project "{folder:Code}" asks for the flow library at no particular version')
def step_asks_for_any(context, folder):
    _rehearsal(context).project_asks_for(folder, rr.FLOW_LIBRARY)


@when('the developer starts the flow "{flow:Code}" in an empty folder named "{folder:Code}"')
def step_starts_in_folder(context, flow, folder):
    context.project_commands.started_flow(folder, flow)


@when("the developer locks the project's libraries")
@when("the developer locks the project's libraries, fixing the exact version of each")
@when("locks the project's libraries, fixing the exact version of each")
def step_locks(context):
    _rehearsal(context).lock()


@when("the developer adds the Postgres connector to the project")
def step_adds_connector(context):
    _rehearsal(context).add_library(rr.POSTGRES_CONNECTOR)


@then('both are fixed at version "{version:Code}"')
def step_both_fixed(context, version):
    _ok(_rehearsal(context).locked_problem(version, rr.FLOW_LIBRARY, rr.POSTGRES_CONNECTOR))


@then('the flow library is fixed at version "{version:Code}"')
def step_library_fixed(context, version):
    _ok(_rehearsal(context).locked_problem(version, rr.FLOW_LIBRARY))


@then('the flow library and the command line come from the product\'s package index, at version "{version:Code}"')
def step_ours_from_our_index(context, version):
    _ok(_rehearsal(context).locked_problem(version, rr.FLOW_LIBRARY, rr.COMMAND_LINE))


@then('it comes from the product\'s package index, at version "{version:Code}"')
def step_connector_from_our_index(context, version):
    _ok(_rehearsal(context).locked_problem(version, rr.POSTGRES_CONNECTOR))


@then("the public package index was asked for none of the product's packages")
def step_public_index_not_asked(context):
    _ok(_rehearsal(context).public_index_problem())


# -- an operator's setup ----------------------------------------------------------------


@given('a machine with only the setup file of version "{version:Code}", and a new, empty Postgres 18 database')
def step_setup_file_only(context, version):
    context.standard_setup.prepare_from_release(version)


@given('another image was put in the image registry (the place images are fetched from) as "{version:Code}"')
def step_other_image(context, version):
    context.standard_setup.put_another_image(version)


@when("the operator fills in the settings and starts the setup")
def step_fill_and_start(context):
    context.standard_setup.start()


@then('the product, its worker and its database upgrade run the image that version "{version:Code}" was released with')
def step_run_released_image(context, version):
    problems = context.standard_setup.released_image_problems()
    assert not problems, "; ".join(problems)
