"""Steps of the secrets-key capability: an administrator gives the server a new key for secrets and
moves the stored secrets to it (pages/secrets_key.py), on the connection "erp-prices"
(pages/connection_project.py). Setting the API key, and a server without a key, are
connections_steps.py's; a quoted value is its CText."""

from behave import given, then, when


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


@given("an administrator has added a package index with a password")
def step_index_with_password(context):
    context.secrets_key.index_added()


@given('the operator has set the secret "{secret:CText}" of "{name:CText}" under a key that is lost since')
def step_set_under_lost_key(context, secret, name):
    context.connection_project.ensure_recorded()
    context.secrets_key.set_under_a_lost_key(name, secret)


@given("the server has been given a new key for secrets, the one before it as the previous key")
def step_new_key(context):
    context.secrets_key.key_changed()


@given("the administrator has moved the secrets to the new key")
def step_has_moved(context):
    context.secrets_key.move()
    _ok(context.secrets_key.said_previous_can_go())


@when("the administrator moves the secrets to the new key")
def step_moves(context):
    context.secrets_key.move()


@when('the administrator moves the secrets to the new key, giving the reason "{reason:CText}"')
def step_moves_with_reason(context, reason):
    context.secrets_key.move(reason)


@then("the command says {count:d} secrets were moved, and that the previous key can be removed")
def step_says_moved_and_removable(context, count):
    _ok(context.secrets_key.said_moved(count))
    _ok(context.secrets_key.said_previous_can_go())


@then("the command says no secret was left to move, and that the previous key can be removed")
def step_says_none_left(context):
    _ok(context.secrets_key.said_moved(0))
    _ok(context.secrets_key.said_previous_can_go())


@then("the command says 1 secret was moved")
def step_says_one_moved(context):
    _ok(context.secrets_key.said_moved(1))


@then('with the previous key removed, testing the connection "{name:CText}" says OK')
def step_works_without_previous(context, name):
    context.secrets_key.previous_key_removed()
    context.connections.test(name)
    _ok(context.connections.test_said_ok())


@given('the connection "{name:CText}" shows who set the secret "{secret:CText}" and when')
def step_shows_who_set(context, name, secret):
    context.secrets_key.look_at_secret(name, secret)


@then('the connection "{name:CText}" shows the secret "{secret:CText}" exactly as before the move')
def step_shows_as_before(context, name, secret):
    _ok(context.secrets_key.shows_as_before(name, secret))


@then('it names the secret "{secret:CText}" of "{name:CText}" as one no key opens, to be set again')
def step_names_lost(context, secret, name):
    _ok(context.secrets_key.named_as_not_moved(name, secret))


@then('the audit log records one move of {count:d} secret by that administrator, with the command and the reason "{reason:CText}"')
def step_audited_once(context, count, reason):
    _ok(context.secrets_key.audit_problems(count, reason))


@then("no output, log line or audit record holds the API key or either key for secrets")
def step_no_secret_anywhere(context):
    places = context.secrets_key.places_holding_a_secret_or_key()
    assert not places, "a secret or a key is in: %r" % places


@then("the move is refused, saying to give the server a key for secrets first")
def step_refused_without_key(context):
    _ok(context.connections.refused_for_no_key())
