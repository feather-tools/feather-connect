"""Steps of the package-registry capability: the developer's package file
published into an environment's registry, the environment's package indexes
and limits, and what the registry and the audit log keep
(pages/package_publishing.py).

Every quoted value is a Said: text with no quote in it, so a step's line never
matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when
from pages import package_publishing as pp


@parse.with_pattern(r'[^"]+')
def _said(text):
    """A quoted value: any text without a quote."""
    return text


register_type(Said=_said)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _registry(context):
    """The developer's package files and the environment's registry."""
    return context.package_publishing


# -- Given -----------------------------------------------------------------


@given('the developer has built "{package:Said}", which uses the library "{library:Said}"')
def step_built_with_library(context, package, library):
    _registry(context).build(package, libraries=[library])


@given('the developer has built "{package:Said}", which uses the library "{library:Said}", carrying its libraries')
def step_built_carrying(context, package, library):
    _registry(context).build(package, libraries=[library], bundle=True)


@given('the developer has built "{package:Said}" without its libraries')
def step_built_without_libraries(context, package):
    _registry(context).build(package, libraries=[pp.LIBRARY])


@given('the developer has built "{package:Said}", whose lock says to fetch "{library:Said}" from another address')
def step_built_lock_elsewhere(context, package, library):
    _registry(context).build(package, libraries=[library])
    _ok(_registry(context).lock_names_developers_index(library))


@given('the developer has built "{package:Said}" with a flow library newer than "{environment:Said}" supports')
def step_built_newer_flow_library(context, package, environment):
    _registry(context).build_for_newer_flow_library(package)


@given('the developer has changed the flow and built it again as "{package:Said}"')
def step_changed_and_built_again(context, package):
    _registry(context).change_and_build_again(package)


@given('the developer has published "{package:Said}" to "{environment:Said}"')
def step_published(context, package, environment):
    _registry(context).publish(environment, package)
    _ok(_registry(context).published())


@given('the package index of "{environment:Said}" serves "{library:Said}" with different contents')
def step_index_serves_other_contents(context, environment, library):
    _registry(context).serves_other_contents(environment, library)


@given('an administrator has listed only the team\'s own package index for "{environment:Said}"')
def step_only_teams_index(context, environment):
    _registry(context).environment(environment)


@given('an administrator has listed the team\'s own package index for "{environment:Said}" with a password')
def step_teams_index_with_password(context, environment):
    _registry(context).environment(environment, password=pp.INDEX_PASSWORD)


@given('"{environment:Said}" can reach no package index')
def step_no_index(context, environment):
    _registry(context).reaches_no_index(environment)


@given('the developer\'s upload of "{package:Said}" to "{environment:Said}" was cut off halfway')
def step_upload_cut_off(context, package, environment):
    _registry(context).upload_cut_off(environment, package)


@given('the publishing token "{token:Said}" for "{environment:Said}" has published {count:d} versions in the last '
       "hour")  # fmt: skip
def step_token_published_earlier(context, token, environment, count):
    _registry(context).published_earlier(environment, token, count)


@given('the registry of "{environment:Said}" holds as much as its quota allows')
def step_registry_full(context, environment):
    _registry(context).fill_registry(environment)


@given('the developer has a viewer\'s token for "{environment:Said}"')
def step_developers_viewer_token(context, environment):
    _registry(context).with_viewers_token(environment)


@given('the developer has the publishing token "{token:Said}" for "{environment:Said}"')
def step_developers_publishing_token(context, token, environment):
    _registry(context).with_publishing_token(environment, token)


@given('the developer has the publishing token "{token:Said}" for the protected environment "{environment:Said}"')
def step_publishing_token_protected(context, token, environment):
    _registry(context).with_publishing_token(environment, token, protected=True)


# -- When ------------------------------------------------------------------


@when('the developer publishes it to "{environment:Said}"')
@when('the developer publishes it to "{environment:Said}" again')
@when('the developer publishes the same file to "{environment:Said}" again')
def step_publish_it(context, environment):
    _registry(context).publish(environment)


@when('the developer publishes "{package:Said}" to "{environment:Said}"')
@when('the developer publishes "{package:Said}" to "{environment:Said}" with that token')
@when('the developer publishes "{package:Said}" to "{environment:Said}" with that token, giving no reason')
def step_publish_package(context, package, environment):
    _registry(context).publish(environment, package)


@when("a day has passed")
def step_a_day_passes(context):
    _registry(context).a_day_later()


@when('the administrator looks at the package indexes of "{environment:Said}"')
def step_look_at_indexes(context, environment):
    _registry(context).look_at_indexes(environment)


# -- Then ------------------------------------------------------------------


@then('"{environment:Said}" keeps "{package:Said}" with its checksum')
def step_keeps_with_checksum(context, environment, package):
    _ok(_registry(context).published_if_by_command())
    _ok(_registry(context).keeps_built_version())


@then('"{environment:Said}" keeps "{package:Said}"')
def step_keeps(context, environment, package):
    _ok(_registry(context).published_if_by_command())
    _ok(_registry(context).keeps_version(package))


@then('"{environment:Said}" keeps no version')
def step_keeps_no_version(context, environment):
    _ok(_registry(context).keeps_no_version())


@then('it keeps "{library:Said}" for it')
def step_keeps_library(context, library):
    _ok(_registry(context).keeps_library(library))


@then('"{environment:Said}" keeps "{package:Said}" and "{library:Said}"')
def step_keeps_both(context, environment, package, library):
    _ok(_registry(context).published())
    _ok(_registry(context).keeps_version(package))
    _ok(_registry(context).keeps_library(library, package))
    _ok(_registry(context).library_line(library, pp.BUNDLED))


@then('"{environment:Said}" keeps "{library:Said}", fetched from the team\'s own index')
def step_keeps_fetched_from_team(context, environment, library):
    _ok(_registry(context).keeps_library(library))
    _ok(_registry(context).fetched_from_team_index(library))


@then("nothing was fetched from the other address")
def step_nothing_from_other_address(context):
    _ok(_registry(context).nothing_fetched_from_developers_index())


@then('the publish fails, saying "{library:Said}" does not match the hash its lock gives')
def step_fails_hash(context, library):
    _ok(_registry(context).refused(pp.NOT_ITS_HASH % pp.split(library)))


@then('"{environment:Said}" does not keep "{package:Said}"')
def step_does_not_keep(context, environment, package):
    _ok(_registry(context).keeps_nothing_of_built())


@then("the publish fails, saying the package index could not be reached and to build the file with its libraries")
def step_fails_unreachable(context):
    _ok(_registry(context).refused(pp.UNREACHABLE, pp.WITH_ITS_LIBRARIES))


@then('the publish fails, saying the flow library\'s version is not supported by "{environment:Said}" and to upgrade '
      "the server or build with an older flow library")  # fmt: skip
def step_fails_contract(context, environment):
    _ok(_registry(context).refused(pp.CONTRACT_REFUSED % environment, pp.UPGRADE_OR_OLDER))


@then('the publish fails, saying "{package:Said}" is already published with another checksum and to raise the '
      "version")  # fmt: skip
def step_fails_other_checksum(context, package):
    _ok(_registry(context).refused(pp.OTHER_CHECKSUM % pp.split(package), pp.RAISE_THE_VERSION))


@then('the answer says "{package:Said}" is already published')
def step_already_published(context, package):
    _ok(_registry(context).already_published(package))


@then('"{environment:Said}" holds nothing of that upload')
def step_holds_nothing(context, environment):
    _ok(_registry(context).keeps_nothing_of_cut_off())


@then("the publish fails, saying the token may publish {count:d} versions an hour")
def step_fails_rate(context, count):
    _ok(_registry(context).refused(pp.RATE % count))


@then("the publish fails, saying the registry's quota is used up and an administrator can raise it")
def step_fails_quota(context):
    _ok(_registry(context).refused(*pp.QUOTA_USED_UP))


@then("the publish fails, saying publishing needs an operator")
def step_fails_needs_operator(context):
    _ok(_registry(context).refused(pp.NEEDS_AN_OPERATOR))


@then('the audit log records the publish of "{package:Said}" with its checksum and the token "{token:Said}"')
def step_audit_publish(context, package, token):
    _ok(_registry(context).published())
    _ok(_registry(context).audit_problems(package, token))


@then("the team's own index is listed with its password shown as set")
def step_index_password_set(context):
    _ok(_registry(context).index_listed_with_password_set())
