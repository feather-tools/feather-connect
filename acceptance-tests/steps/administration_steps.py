"""Steps of the dashboard's Administration pages (users-and-access, package-registry): the users, the API
tokens, the audit log and the registry (pages/administration_pages.py), on the run's own dashboard.

Who is signed in, and a user added from the command line, are in users_and_access_steps.py."""

from behave import given, then, when

from pages.administration_pages import INDEX, INDEX_USER, OK, SECRET, UNAUTHORIZED
from support.world import OTHER_COMPUTER, THE_USER


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


# -- the users ------------------------------------------------------------------------------------


@given('the user is signed in as "{name}", an operator')
def step_signed_in_operator(context, name):
    if name not in context.user_commands.passwords:
        context.user_commands.add_with_own_password(name, "operator", "olive-own-password-1")
    context.world.signed_in(THE_USER, name, context.user_commands.password_of(name), fresh=True)


@when("the user opens the users page")
def step_open_users(context):
    context.users_pages.open()


@then("the user is refused the page")
def step_refused_page(context):
    _ok(context.users_pages.refused_problem())


@when('the user adds "{name}" as an {role} on the users page, with the first password "{password}"')
def step_add_user(context, name, role, password):
    context.added = (name, password)
    context.users_pages.add(name, role, password)


@then('the users page lists "{name}", an {role}')
def step_users_list(context, name, role):
    _ok(context.users_pages.lists_problem(name, role))


@then('signing in as "{name}" with that password asks for a password of their own')
def step_asks_for_own_password(context, name):
    added, password = context.added
    assert added == name, "the user added is %s, not %s" % (added, name)
    with context.world.on(OTHER_COMPUTER):
        context.sign_in_page.sign_in(name, password)
        problems = context.choose_password.problems()
    assert not problems, "; ".join(problems)


@given('"{name}" is signed in on another computer')
def step_signed_in_elsewhere(context, name):
    context.world.signed_in(OTHER_COMPUTER, name, context.user_commands.password_of(name), fresh=True)


@when('the user resets the password of "{name}" to "{password}" on their page')
def step_reset_password(context, name, password):
    context.added = (name, password)  # what "signing in ... with that password" signs in with
    context.users_pages.reset_password(name, password)
    _ok(context.users_pages.reset_said_problem(name))


@then('"{name}" is signed out on the other computer, and the password "{password}" is refused')
def step_signed_out_elsewhere(context, name, password):
    with context.world.on(OTHER_COMPUTER):
        context.sign_in_page.open_dashboard()
        problems = context.sign_in_page.asked_to_sign_in_problems()
        context.sign_in_page.sign_in(name, password)
        problems += context.sign_in_page.refusal_problems()
    assert not problems, "; ".join(problems)


@given('the user has the page of "{name}" open')
def step_user_page_open(context, name):
    context.users_pages.open_user(name)


@given('the operator has made "{name}" an {role} from the command line')
@given('the operator has made "{name}" a {role} from the command line')
def step_made_from_command_line(context, name, role):
    context.user_commands.set_role(name, role)
    ended_well, why = context.user_commands.last_ended_well()
    assert ended_well, why


@when('the user makes "{name}" an {role} on that page')
def step_make_on_that_page(context, name, role):
    context.users_pages.make(role)


@then('the page says someone else changed "{name}" since it was read, and shows an {role}')
@then('the page says someone else changed "{name}" since it was read, and shows a {role}')
def step_changed_meanwhile(context, name, role):
    _ok(context.users_pages.changed_meanwhile_problem(name, role))


@given('the user has made "{name}" an {role} on their page')
def step_has_made_on_their_page(context, name, role):
    context.users_pages.open_user(name)
    context.users_pages.make(role)
    _ok(context.users_pages.shows_role_problem(role))


@when('the user gives "{name}" the right to see personal data on their page')
def step_give_personal_data(context, name):
    context.users_pages.give_personal_data(name)


@then('the page of "{name}" shows they may see personal data')
def step_shows_personal_data(context, name):
    _ok(context.users_pages.sees_personal_data_problem(name))


# -- the API tokens ---------------------------------------------------------------------------------


@when('the user makes the token "{name}" on the tokens page')
def step_make_token(context, name):
    context.tokens_page.make(name)


@then("the token is shown, never used")
def step_token_never_used(context):
    _ok(context.tokens_page.shown_never_used_problem())


@when("the token is used")
def step_use_token(context):
    status = context.tokens_page.use()
    assert status == OK, "the token was answered %s, not %s" % (status, OK)


@then("the tokens page shows when it was last used")
def step_token_last_used(context):
    _ok(context.tokens_page.used_problem())


@then("it is not shown when the user opens the tokens page again")
def step_token_not_shown(context):
    _ok(context.tokens_page.not_shown_problem())


@when('the user revokes the token "{name}"')
def step_revoke_token(context, name):
    context.tokens_page.revoke(name)


@then('the tokens page lists "{name}" as revoked, and it no longer works')
def step_token_revoked(context, name):
    _ok(context.tokens_page.revoked_problem(name))
    status = context.tokens_page.use()
    assert status == UNAUTHORIZED, "the revoked token was answered %s, not %s" % (status, UNAUTHORIZED)


# -- the audit log ----------------------------------------------------------------------------------


@when('the user narrows the audit log to what "{who}" did to "{item}"')
def step_narrow_audit(context, who, item):
    context.audit_pages.narrow(who, item)


@then('it lists "{who}" changing the role of "{name}" from {before} to {after}')
def step_lists_role_change(context, who, name, before, after):
    _ok(context.audit_pages.change_problem(who, name, "role", before, after))


@then("opening the same address again lists the same")
def step_same_address(context):
    first = context.audit_pages.listed()
    again = context.audit_pages.open_again()
    assert first and first == again, "the address lists %r, then %r" % (first, again)


# -- the registry -------------------------------------------------------------------------------------


@when("the user adds the team's own package index on the registry page, with a password")
def step_add_index(context):
    context.registry_pages.add(INDEX, INDEX_USER, SECRET)


@then("the registry page lists the index")
def step_registry_lists(context):
    _ok(context.registry_pages.lists_problem(listed=True))


@when("the user removes the index, after being told that libraries then come from the public index")
def step_remove_index(context):
    context.registry_pages.remove()


@then("the registry page no longer lists the index")
def step_registry_lists_no_more(context):
    _ok(context.registry_pages.lists_problem(listed=False))


@when("the user adds a package index whose address holds a password")
def step_add_index_with_password(context):
    context.registry_pages.add_with_password_in_address()


@then("the user is told to give the password in its own field")
def step_told_own_field(context):
    _ok(context.registry_pages.credentials_refused_problem())


@then("the password is nowhere on the page")
def step_password_nowhere(context):
    _ok(context.registry_pages.secret_shown_problem())


@when("the user sets the registry to {count:d} publishes an hour")
def step_allow_publishes(context, count):
    context.registry_pages.allow_publishes(count)


@then("the registry page shows {count:d} publishes an hour")
def step_shows_publishes(context, count):
    _ok(context.registry_pages.publishes_problem(count))
