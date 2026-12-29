"""Steps of the connections capability: what an operator sees, sets, clears and tests
of a connection's values with `fcon connections` (pages/connection_commands.py),
on the package "shop-flows" whose dataset reads through the connection
"erp-prices" (pages/connection_project.py), and what a run of its flow gets
(pages/workers.py).

Testing a connection and a run of the flow that reads are shared with the
steps of a connector package's connection (connection_sides_steps.py): given
the till's connection or the dataset "shop-flows.invoices", they go to the
connector packages' project (pages/connector_project.py); given the shop
database's connection "shop-db", testing it goes to the Postgres connector's
project (pages/postgres_project.py), and "shop-file" to the DuckDB-connector scenarios'
(pages/duckdb_project.py); given "shop-pos" or "shop-erp", which sign
in with OAuth2, to the oauth2-sign-in project (pages/oauth2_project.py), whose ERP 1 package's write
side signs in with the read side's client unless the operator sets its own; given "shop-api", a web
API's, to the HTTP connector's project (pages/http_project.py).

Five step texts are shared with catalog-and-settings: '"shop-flows 1.0" has
been recorded', 'the operator has set the ... of ... to ...', 'the operator
sets the ... of ... to ..., giving the reason ...' and '..., giving no
reason', and 'the audit log records the refusal'. They are defined once, in
catalog_and_settings_steps.py, which hands them to the same page objects when
they name the connection or run in this capability.

Every quoted value is a CText: text with no quote in it. A setting the words
name ("base address", "client id", "batch size") is a CSetting."""

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import connection_project as cp
from pages import connector_packages as cpk
from pages import oauth2_packages as o2
from pages import oauth2_project as op


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"base address|client id|batch size")
def _setting(text):
    """A connection's setting as the words name it."""
    return text


register_type(CText=_text, CSetting=_setting)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is_the_connection(name):
    assert name == cp.CONNECTION, "the suite's package reads through the connection %r" % cp.CONNECTION


# -- the package and its connection ---------------------------------------------


@given('"{package_version:CText}" has been recorded, its dataset "{dataset:CText}" reading through the connection '
       '"{name:CText}"')  # fmt: skip
def step_recorded_reading_through(context, package_version, dataset, name):
    _is_the_connection(name)
    context.connection_project.record_as(package_version)
    assert dataset == context.connection_project.dataset, "the suite's dataset is %s" % context.connection_project.dataset


@given('"{package_version:CText}" has been recorded, its dataset "{dataset:CText}" sent by a webhook through the '
       'connection "{name:CText}"')  # fmt: skip
def step_recorded_webhook_through(context, package_version, dataset, name):
    assert name == cp.WEBHOOK_CONNECTION, "the suite's webhook comes through the connection %r" % cp.WEBHOOK_CONNECTION
    context.connection_project.record_as(package_version, webhook=True)
    assert dataset == context.connection_project.dataset, "the suite's dataset is %s" % context.connection_project.dataset


@given('"{package_version:CText}" has been recorded, its code giving the connection "{name:CText}" the base address '
       '"{address:CText}" and no client id')  # fmt: skip
def step_recorded_base_address_no_client(context, package_version, name, address):
    _is_the_connection(name)
    context.connection_project.record_as(package_version, base_address=address)


@given('"{package_version:CText}" has been recorded, its code giving the connection "{name:CText}" the base address '
       '"{address:CText}"')  # fmt: skip
def step_recorded_base_address(context, package_version, name, address):
    _is_the_connection(name)
    context.connection_project.record_as(package_version, base_address=address)


@given('"{package_version:CText}" has been recorded, the connection "{name:CText}" having a batch size, a whole number')
def step_recorded_batch_size(context, package_version, name):
    _is_the_connection(name)
    context.connection_project.record_as(package_version, with_batch_size=True)


@given('"{package_version:CText}" has been recorded, the connection "{name:CText}" needing the secret "{secret:CText}"')
def step_recorded_needing_secret(context, package_version, name, secret):
    _is_the_connection(name)
    assert secret == cp.SECRET, "the suite's connection needs the secret %r" % cp.SECRET
    context.connection_project.record_as(package_version)


# -- the operator's values, as setup --------------------------------------------------


@given('the operator has set the secret "{secret:CText}" of "{name:CText}"')
def step_has_set_secret(context, secret, name):
    context.connection_project.ensure_recorded()
    context.connections.has_set_secret(name, secret, cp.ACCEPTED_KEY)


@given('the operator has set the secret "{secret:CText}" of "{name:CText}" to "{value:CText}"')
def step_has_set_secret_to(context, secret, name, value):
    context.connection_project.ensure_recorded()
    context.connections.has_set_secret(name, secret, value)


@given('the operator has set the secret "{secret:CText}" of "{name:CText}" to the key the ERP accepts')
def step_has_set_accepted_key(context, secret, name):
    context.connection_project.ensure_recorded()
    context.connections.ready_to_connect(name)
    context.connections.has_set_secret(name, secret, cp.ACCEPTED_KEY)


@given('the operator has set the secret "{secret:CText}" of "{name:CText}" to a key the ERP refuses')
def step_has_set_refused_key(context, secret, name):
    context.connection_project.ensure_recorded()
    context.connections.ready_to_connect(name)
    context.connections.has_set_secret(name, secret, cp.REFUSED_KEY)


@given('the operator has set the base address of "{name:CText}" to "{address:CText}" and its secret '
       '"{secret:CText}" to "{value:CText}"')  # fmt: skip
def step_has_set_address_and_secret(context, name, address, secret, value):
    context.connection_project.ensure_recorded()
    context.connections.ready_to_connect(name)
    context.connections.has_set(name, "base address", address)
    context.connections.has_set_secret(name, secret, value)


@given('the read side of "{name:CText}" has been set with client details ERP 1 accepts')
def step_erp_read_side_client(context, name):
    assert name == o2.ERP_CONNECTION, "ERP 1's connection is %s" % o2.ERP_CONNECTION
    context.oauth2_project.use_erp_side(op.READ, op.ERP_CLIENT_DETAILS)


@given('the write side of "{name:CText}" has been set with ERP 1\'s addresses only')
def step_erp_write_side_addresses(context, name):
    assert name == o2.ERP_CONNECTION, "ERP 1's connection is %s" % o2.ERP_CONNECTION
    context.oauth2_project.use_erp_side(op.WRITE, op.ERP_ADDRESSES_ONLY)


@given("the server has no key to encrypt secrets with")
def step_no_key(context):
    context.connection_project.ensure_recorded()
    context.connections.server_without_key()


@given('two operators have read the {setting:CSetting} of "{name:CText}" at the same version')
def step_two_operators_read(context, setting, name):
    context.connection_project.ensure_recorded()
    context.connections.read_version(name, setting)
    context.connections.read_version(name, setting)  # the second reads the same version
    context.read_meant = (name, setting)


@given('the first has set it to "{value:CText}"')
def step_first_has_set(context, value):
    name, setting = context.read_meant
    version = context.connections.read_versions[(name, setting)]
    result = context.connections.set(name, setting, value, reason=cc.FIRST_OPERATOR_REASON, version=version)
    assert result.ended_well(), "the first operator's change did not work: %r" % result


# -- what the operator does ----------------------------------------------------------


@when("the operator lists the connections")
def step_lists(context):
    context.connections.list_connections()


@when('the operator looks at the connection "{name:CText}"')
def step_looks_at(context, name):
    context.connection_meant = name


@when('the operator clears the {setting:CSetting} of "{name:CText}", giving the reason "{reason:CText}"')
def step_clears(context, setting, name, reason):
    context.connections.clear(name, setting, reason=reason)


@when('the operator sets the secret "{secret:CText}" of "{name:CText}" to "{value:CText}", giving the reason '
      '"{reason:CText}"')  # fmt: skip
def step_sets_secret(context, secret, name, value, reason):
    context.connections.set_secret(name, secret, value, reason=reason)


@when('the operator sets the secret "{secret:CText}" of "{name:CText}", giving the reason "{reason:CText}"')
def step_sets_secret_no_value_named(context, secret, name, reason):
    context.connections.set_secret(name, secret, cc.SECRET_OF_NO_CONSEQUENCE, reason=reason)


@when('the second sets it to "{value:CText}", at the version read')
def step_second_sets(context, value):
    name, setting = context.read_meant
    version = context.connections.read_versions[(name, setting)]
    context.connections.set(name, setting, value, reason=cc.SECOND_OPERATOR_REASON, version=version)


@when('the operator tests the connection "{name:CText}"')
def step_tests(context, name):
    if context.connector_project.is_connection(name):
        context.connector_project.test()
    elif context.postgres_project.is_connection(name):
        context.postgres_project.test()
    elif context.duckdb_project.is_connection(name):
        context.duckdb_project.test()
    elif context.oauth2_project.is_connection(name):
        context.oauth2_project.test(name)
    elif context.http_project.is_connection(name):
        context.http_project.test()
    else:
        context.connections.test(name)


@when("someone reads every table of the database")
def step_reads_every_table(context):
    context.database_scan_meant = True


@when('a run of the flow that reads "{dataset:CText}" ends')
def step_run_ends(context, dataset):
    if dataset == context.connector_project.full_name(cpk.INVOICES):
        context.connector_project.run_read()
        return
    assert dataset == context.connection_project.dataset, "the suite's dataset is %s" % context.connection_project.dataset
    _ok(context.connections.run_the_read())


# -- what is shown -------------------------------------------------------------------


@then('the list shows "{name:CText}", used by "{used_by:CText}", with {settings:d} of {settings_total:d} settings '
      "set, {secrets:d} of {secrets_total:d} secrets set, and no test yet")  # fmt: skip
def step_list_shows(context, name, used_by, settings, settings_total, secrets, secrets_total):
    _ok(context.connections.lists(name, used_by, (settings, settings_total), (secrets, secrets_total)))


@then('the list shows "{name:CText}", used by "{used_by:CText}", with {secrets:d} of {secrets_total:d} secrets set')
def step_list_shows_secrets(context, name, used_by, secrets, secrets_total):
    _ok(context.connections.lists_secrets(name, used_by, (secrets, secrets_total)))


@then('it shows the {setting:CSetting} "{value:CText}", from the code')
def step_it_shows_from_code(context, setting, value):
    _ok(context.connections.shows_from_code(context.connection_meant, setting, value))


@then("it shows the {setting:CSetting} as not set")
def step_it_shows_not_set(context, setting):
    _ok(context.connections.shows_not_set(context.connection_meant, setting))


@then('the connection "{name:CText}" shows the {setting:CSetting} "{value:CText}", from the operator, with who '
      "changed it and when")  # fmt: skip
def step_shows_operator_value(context, name, setting, value):
    _ok(context.connections.shows_operator_value(name, setting, value))


@then('the connection "{name:CText}" shows the {setting:CSetting} "{value:CText}", from the code')
def step_shows_from_code(context, name, setting, value):
    _ok(context.connections.shows_from_code(name, setting, value))


@then('the connection "{name:CText}" shows the {setting:CSetting} "{value:CText}"')
def step_shows_value(context, name, setting, value):
    _ok(context.connections.shows_value(name, setting, value))


@then('the connection "{name:CText}" shows the secret "{secret:CText}" as set, with who set it and when')
def step_shows_secret_set(context, name, secret):
    _ok(context.connections.shows_secret_set(name, secret))


@then('the connection "{name:CText}" shows the secret "{secret:CText}" as set, at the time of the second change')
def step_shows_secret_second_change(context, name, secret):
    _ok(context.connections.shows_secret_set_at_second_change(name, secret))


@then('no output, log line or audit record holds "{value:CText}"')
def step_nowhere_in_output(context, value):
    places = context.connections.places_holding(value)
    assert not places, "%r is held in: %s" % (value, "; ".join(places))


@then('"{value:CText}" is found nowhere')
def step_found_nowhere(context, value):
    assert getattr(context, "database_scan_meant", False), "no one has read every table"
    places = context.connections.database_places_holding(value)
    assert not places, "%r is found in: %s" % (value, "; ".join(places))


# -- refusals and the audit log ---------------------------------------------------------


@then("the change is refused, saying the batch size is a whole number")
def step_refused_whole_number(context):
    _ok(context.connections.refused_as_not_a_whole_number())


@then("the change is refused, saying to give the server a key for secrets first")
def step_refused_no_key(context):
    _ok(context.connections.refused_for_no_key())


@then("the change is refused, saying every change to a connection needs a reason")
def step_refused_no_reason(context):
    _ok(context.connections.refused_for_no_reason())


@then("the change is refused, saying someone else changed the {setting:CSetting} since it was read")
def step_refused_changed_since(context, setting):
    _ok(context.connections.refused_as_changed_since_read(setting))


@then('the audit log records the {setting:CSetting} of "{name:CText}" changed from no operator value to '
      '"{value:CText}", with the reason "{reason:CText}"')  # fmt: skip
def step_audit_change(context, setting, name, value, reason):
    _ok(context.connections.audit_change_problems(name, setting, value, reason))


# -- tests and runs ---------------------------------------------------------------------


@then("the test says OK")
def step_test_ok(context):
    _ok(context.connections.test_said_ok())


@then("the test fails, saying the ERP refused the key")
def step_test_failed(context):
    _ok(context.connections.test_failed_saying(cp.ERP_REFUSED))


@then('the connection "{name:CText}" shows its last test as OK, with its time')
def step_last_test_ok(context, name):
    _ok(context.connections.shows_last_test_ok(name))


@then('the connection "{name:CText}" shows its last test as failed, with the reason and its time')
def step_last_test_failed(context, name):
    _ok(context.connections.shows_last_test_failed(name, cp.ERP_REFUSED))


@then('the read used the base address "{address:CText}" and the key "{key:CText}"')
def step_read_used(context, address, key):
    _ok(context.connections.read_used(address, key))


@then("the run's log shows the key only masked")
def step_log_masked(context):
    _ok(context.connections.log_masks(context.connections.secret_values[-1]))
