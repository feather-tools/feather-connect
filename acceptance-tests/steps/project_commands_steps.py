"""Steps of the project-commands capability: a developer's project, started,
checked, run, tested and built with the `fcon` project commands
(pages/project_commands.py), or started from a template (pages/template_project.py).

Every quoted value is a Code: text with no quote in it, so a step's line never
matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

from pages import project_commands as pc


@parse.with_pattern(r'[^"]+')
def _code(text):
    return text


register_type(Code=_code)


def _ok(problem):
    assert problem is None, problem


def _project(context):
    return context.project_commands


def _template(context):
    return context.template_project


# -- Given -----------------------------------------------------------------


@given('an empty folder named "{folder:Code}"')
def step_empty_folder(context, folder):
    _project(context).empty_folder(folder)


@given('the developer has started the flow "{flow:Code}" in an empty folder named "{folder:Code}"')
def step_started(context, flow, folder):
    _project(context).started_flow(folder, flow)


@given('the developer has started the flow "{flow:Code}" in an empty folder named "{folder:Code}", kept in git')
def step_started_in_git(context, flow, folder):
    _project(context).started_flow(folder, flow, git=True)


@given('the developer has started the flow "{flow:Code}" in an empty folder named "{folder:Code}", its destination '
       'refusing record {record:d}, because "{reason:Code}"')  # fmt: skip
def step_started_refusing(context, flow, folder, record, reason):
    _project(context).started_flow(folder, flow)
    _project(context).destination_refuses(record, reason)


@given('the developer has started the flow "{flow:Code}" in an empty folder named "{folder:Code}", its destination '
       'needing the secret "{secret:Code}"')  # fmt: skip
def step_started_needing_secret(context, flow, folder, secret):
    _project(context).started_flow(folder, flow)
    _project(context).destination_needs_secret()


@given('the developer has started a project from the template "{template:Code}" in an empty folder named "{folder:Code}"')
def step_started_from_template(context, template, folder):
    _template(context).started(template, folder)


@given("the developer has left the key out of the flow's dataset")
def step_no_key(context):
    _project(context).leave_out_key()


@given("the project uses a library that has no ready-made build for ARM processors")
def step_library_without_arm(context):
    _project(context).use_library_without_arm_build()


@given("the developer has built the package once")
def step_built_once(context):
    _project(context).built_with_transform()


@given("the developer has changed what the dataset's transform does, without changing its transform version")
def step_transform_changed_same_version(context):
    _project(context).change_transform(raise_version=False)


@given("the developer has changed what the dataset's transform does, and raised its transform version")
def step_transform_changed_new_version(context):
    _project(context).change_transform(raise_version=True)


@given('the flow imports the module "{module:Code}", which is not installed')
def step_missing_import(context, module):
    _project(context).import_missing(module)


@given("the project's settings no longer say which contract of the flow library the package is written for")
def step_no_contract(context):
    _project(context).drop_contract()


@given('the project\'s settings hold the value of the secret "{secret:Code}"')
def step_project_secret(context, secret):
    _project(context).project_secret(secret)


@given('the flow\'s dataset finds its changes by "{field:Code}"')
def step_changes_by(context, field):
    _project(context).changes_by(field)


@given('the developer\'s local settings give "{secret:Code}" a value')
def step_local_secret(context, secret):
    _project(context).local_secret(secret)


@given('the developer has written a test "{name:Code}" that fails')
def step_failing_test(context, name):
    _project(context).failing_test(name)


# -- When ------------------------------------------------------------------


@when('the developer starts the flow "{flow:Code}" in it')
def step_start_flow(context, flow):
    _project(context).fcon("new", "flow", flow)


@when('the developer starts a project from the template "{template:Code}" in it')
def step_start_from_template(context, template):
    _template(context).start(template)


@when('the developer starts the connector "{connector:Code}"')
def step_start_connector(context, connector):
    _project(context).fcon("new", "connector", connector)


@when("the developer writes a secret's value into the local settings file")
def step_write_local_secret(context):
    _project(context).local_secret("crm_token")


@when("the developer checks the project")
def step_check(context):
    _project(context).fcon("check")


@when("a program checks the project")
def step_check_json(context):
    _project(context).fcon("check", "--json")


@when('the developer runs the flow "{flow:Code}"')
def step_run(context, flow):
    if _template(context).runs_flow(flow):  # a flow of a project started from a template
        _template(context).run(flow)
    else:
        _project(context).fcon("run", flow)


@when('a program runs the flow "{flow:Code}"')
def step_run_json(context, flow):
    _project(context).fcon("run", "--json", flow)


@when("a program runs the project's tests")
def step_test_json(context):
    _project(context).fcon("test", "--json")


@when("the developer builds the package")
def step_build(context):
    _project(context).build()


@when("the developer builds the package with its libraries")
def step_build_bundled(context):
    _project(context).build(pc.BUNDLE_FLAG)


# -- Then ------------------------------------------------------------------


@then("the project's tests pass")
def step_tests_pass(context):
    project = _project(context)
    _ok(project.exited(pc.FINE))  # the `new` before it
    project.fcon("test")
    _ok(project.exited(pc.FINE))
    _ok(project.says(" passed"))


@then('the project\'s tests pass, the connector kit\'s checks of "{connector:Code}" among them')
def step_tests_pass_with_kit(context, connector):
    project = _project(context)
    _ok(project.exited(pc.FINE))
    project.fcon("test", "-v", "--color=no")  # CI sets FORCE_COLOR; colour codes would split the lines
    _ok(project.exited(pc.FINE))
    _ok(project.says("test_%s.py::test_the_destination_is_safe_after_a_crash PASSED" % connector,
                     "test_%s.py::test_the_source_resumes_from_any_position PASSED" % connector))  # fmt: skip


@then("the run reads {read:d} sample records, all {added:d} new")
def step_run_reads(context, read, added):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("read %d, added %d," % (read, added)))


@then("its destination receives all {count:d}")
def step_destination_receives_all(context, count):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("orders-sync-destination: received %d," % count))


@then("its destination receives {count:d} of the {total:d}")
def step_destination_receives_some(context, count, total):
    _ok(_project(context).says("read %d," % total, "orders-sync-destination: received %d," % count))


@then('the run shows record {record:d} set aside, because "{reason:Code}"')
def step_run_set_aside(context, record, reason):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("record %d is set aside: %s" % (record, reason)))


@then('the check passes, listing the flows "{first:Code}" and "{second:Code}" of the package "{package:Code}"')
def step_check_lists_flows(context, first, second, package):
    _ok(_template(context).check_lists(package, [first, second]))


@then('the command says there is no template "{template:Code}", and lists "{first:Code}" and "{second:Code}"')
def step_no_template(context, template, first, second):
    _ok(_template(context).says_no_template(template, (first, second)))


@then("the folder is left empty")
def step_folder_empty(context):
    _ok(_template(context).folder_empty())


@then('the command says the folder already holds the project "{package:Code}"')
def step_holds_project(context, package):
    _ok(_template(context).says_holds_project(package))


@then("the folder's files are as they were")
def step_files_unchanged(context):
    _ok(_template(context).files_unchanged())


@then("git ignores the local settings file")
def step_git_ignores(context):
    _ok(_project(context).ignored_by_git(pc.LOCAL_FILE))


@then("the check passes with no finding")
def step_check_clean(context):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("the check passes."))


@then('it lists the flow "{flow:Code}"')
def step_lists_flow(context, flow):
    _ok(_project(context).says("the flow %s" % flow))


@then('the check fails, saying the module "{module:Code}" is missing')
def step_fails_missing_module(context, module):
    _ok(_project(context).exited(pc.FAILING))
    _ok(_project(context).says(pc.MODULE_MISSING % module))


@then('it says the module "{module:Code}" is missing')
def step_says_missing_module(context, module):
    _ok(_project(context).says(pc.MODULE_MISSING % module))


@then("it says to install the package that gives it")
def step_says_install(context):
    _ok(_project(context).says(pc.INSTALL_IT % "shop_api_client"))


@then("the check fails with {count:d} errors")
def step_fails_with(context, count):
    _ok(_project(context).exited(pc.FAILING))
    _ok(_project(context).says("the check fails with %d errors" % count))


@then("it says to state the contract the package is written for")
def step_says_contract(context):
    _ok(_project(context).says(pc.STATE_THE_CONTRACT, "contract = 1"))


@then("the check fails, saying a secret's value never goes in the project's settings, but in the local settings file")
def step_fails_secret(context):
    _ok(_project(context).exited(pc.FAILING))
    _ok(_project(context).says(pc.NEVER_A_SECRET, pc.LOCAL_FILE))


@then("the answer does not show the secret's value")
def step_no_secret_value(context):
    output = _project(context).answer.output
    assert pc.SECRET_VALUE not in output, output


@then("the check passes with {count:d} warning")
def step_passes_with_warning(context, count):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("the check passes with %d warning" % count))


@then('it warns that a read by "{field:Code}" cannot see a record deleted at the source')
def step_warns_deletes(context, field):
    _ok(_project(context).says("warning: ", pc.NO_DELETES % field))


@then("it warns that the transform changed but its transform version did not, so stored records are not made again")
def step_warns_transform_unversioned(context):
    _ok(_project(context).says("warning: ", pc.TRANSFORM_UNVERSIONED, pc.TRANSFORM_UNVERSIONED_CODE))


@then("the check passes with no warning about the transform")
def step_no_transform_warning(context):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("the check passes"))
    _ok(_project(context).no_transform_warning())


@then('the answer lists one finding, an error of the kind "{code:Code}" at "{where:Code}", with what is wrong and how '
      "to fix it")  # fmt: skip
def step_json_error(context, code, where):
    findings = _project(context).findings()
    assert len(findings) == 1, findings
    finding = findings[0]
    assert (finding["level"], finding["code"], finding["where"]) == ("error", code, where), finding
    assert finding["message"] and finding["fix"], finding


@then('the answer lists one finding, a warning of the kind "{code:Code}"')
def step_json_warning(context, code):
    findings = _project(context).findings()
    assert [(each["level"], each["code"]) for each in findings] == [("warning", code)], findings


@then("the exit code says the check found failing problems")
def step_exit_failing(context):
    _ok(_project(context).exited(pc.FAILING))


@then("the exit code says the tests found failing problems")
def step_exit_tests_failing(context):
    _ok(_project(context).exited(pc.FAILING))


@then("the exit code says the command was fine")
def step_exit_fine(context):
    _ok(_project(context).exited(pc.FINE))


@then("the exit code says the command was used wrongly")
def step_exit_used_wrongly(context):
    _ok(_project(context).exited(pc.USED_WRONGLY))


@then('the answer says the project has no flow "{flow:Code}", and lists "{known:Code}"')
def step_json_no_flow(context, flow, known):
    findings = _project(context).findings()
    assert [each["code"] for each in findings] == ["no-such-flow"], findings
    assert pc.NO_SUCH_FLOW % flow in findings[0]["message"], findings
    assert known in findings[0]["fix"], findings


@then('the run fails, saying the secret "{secret:Code}" has no value')
def step_run_fails_secret(context, secret):
    _ok(_project(context).exited(pc.FAILING))
    _ok(_project(context).says(pc.NO_VALUE % secret))


@then("it says to set it in the local settings file")
def step_says_local_file(context):
    _ok(_project(context).says(pc.LOCAL_FILE))


@then('the answer says {count:d} test failed, naming "{name:Code}"')
def step_json_test_failed(context, count, name):
    answer = _project(context).answer.json()
    assert answer["tests"]["failed"] == count, answer
    failed = [each for each in answer["findings"] if each["code"] == "test-failed"]
    assert len(failed) == count and failed[0]["where"].endswith("::" + name), answer


@then('the package "{package:Code} {version:Code}" is built')
def step_built(context, package, version):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).wheel_built(package, version))


@then('the package file of "{package:Code} {version:Code}" is built, and its checksum shown')
def step_package_file_built(context, package, version):
    _ok(_project(context).package_file_built(package, version))


@then('the package file of "{package:Code} {version:Code}" carries every library the project uses')
def step_carries_libraries(context, package, version):
    _ok(_project(context).carries_every_library(package, version))


@then("the finding names that library, saying to choose a version that has one")
def step_finding_names_library(context):
    _ok(_project(context).says(pc.NO_ARM_BUILD % (pc.FAST_SUMS, pc.FAST_SUMS_VERSION),
                               pc.CHOOSE_ANOTHER_VERSION % pc.FAST_SUMS))  # fmt: skip


@then('its catalog lists the flow "{flow:Code}"')
def step_catalog_lists(context, flow):
    flows = _project(context).catalog_flows("shop-flows", "0.1.0")
    assert flow in flows, flows


@then("nothing is built")
def step_nothing_built(context):
    _ok(_project(context).exited(pc.FAILING))
    _ok(_project(context).nothing_built())


@then('the check\'s finding is shown, saying the dataset "{dataset:Code}" has no key')
def step_build_finding(context, dataset):
    _ok(_project(context).says(pc.NO_KEY % dataset))


# -- newest-version-wins: a full read whose source can't fetch -------------------------------------------------


@given("a project whose orders are polled in full from a source that can't fetch an order by its key")
def step_polled_without_fetch(context):
    _project(context).started_flow("shop-flows", "orders-sync")
    _project(context).orders_listed_without_fetch(pushed=False)


@then("the check passes with a warning that orders deleted at the source are kept, and to add a fetch by key to the "
      "source")  # fmt: skip
def step_passes_warning_no_fetch(context):
    _ok(_project(context).exited(pc.FINE))
    _ok(_project(context).says("warning: ", pc.FULL_READ_WITHOUT_FETCH, pc.FETCH))
