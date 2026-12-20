"""Steps of the connector-packages capability: a flow package, "shop-flows", that
uses the till connector package's stream "invoices" and operation "prices" by
name, adds or builds on a stream of its own, uses the customer's own loyalty
connector package, and is recorded in the catalog with the packages' versions
(pages/connector_project.py, which writes the packages, the till they talk to,
and reads what the recorded catalog holds).

The listing of the connector packages in use is read twice, as the requirement
says: from `fcon connectors list` and from the dashboard's Connectors pages, the
list and each package's page (pages/connector_listing.py); each Then step
checks both.

Every quoted value is a PText: text with no quote in it. An option the words
name ("price list", "batch size") is a POption; a package's version, a PVersion;
how a stream reads ("changes since a time"), a PReading; why an operation is
safe to repeat ("updates by key"), a PRepeat; a limit's period, a PPer."""

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import connector_packages as cpk
from pages import connector_project as kp


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"price list|batch size|look-back|page size")
def _option(text):
    """An option of a stream or operation, as the words name it."""
    return text


@parse.with_pattern(r"\d+(\.\d+)+")
def _version(text):
    """A package's version: 1.2."""
    return text


@parse.with_pattern(r"changes since a time|full reads|events")
def _reading(text):
    """How a stream finds its changes, as the words name it."""
    return text


@parse.with_pattern(r"updates by key|writes in the same transaction|sends an idempotency key|writes by an external id|"
                    r"searches before it writes")  # fmt: skip
def _repeat(text):
    """Why an operation is safe to repeat, as the words name it."""
    return text


@parse.with_pattern(r"minute|day")
def _per(text):
    """The period of a call limit."""
    return text


register_type(PText=_text, POption=_option, PVersion=_version, PReading=_reading, PRepeat=_repeat, PPer=_per)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given == expected, "the suite's %s is %r, not %r" % (what, expected, given)


# -- what the packages offer ----------------------------------------------------------


@given('the till connector package offers the stream "{stream:PText}", keyed by "{key:PText}", its changes found by '
       '"{change:PText}"')  # fmt: skip
def step_till_offers_stream(context, stream, key, change):
    _ok(cpk.offers_stream(stream, key=key, change=change))
    context.connector_project.ensure_installed()


@given('the till connector package offers the general stream "{stream:PText}"')
def step_till_offers_general_stream(context, stream):
    _ok(cpk.offers_general_stream(stream))
    context.connector_project.ensure_installed()


@given('the till connector package offers the general operation "{operation:PText}"')
def step_till_offers_general_operation(context, operation):
    _ok(cpk.offers_general_operation(operation))
    context.connector_project.ensure_installed()


@given('the till connector package\'s stream "{stream:PText}" is keyed by "{key:PText}"')
def step_till_stream_keyed(context, stream, key):
    _ok(cpk.offers_stream(stream, key=key))
    context.connector_project.ensure_installed()


@given('the till connector package offers the operation "{operation:PText}", keyed by "{key:PText}"')
def step_till_offers_operation(context, operation, key):
    _ok(cpk.offers_operation(operation, key=key))
    context.connector_project.ensure_installed()


@given('the till connector package lets a flow set the {allowed:POption} of the operation "{operation:PText}", and not '
       "its {refused:POption}")  # fmt: skip
def step_till_lets_set(context, allowed, operation, refused):
    project = context.connector_project
    _ok(cpk.offers_operation(operation))
    assert cpk.lets_set(operation, allowed), "the suite's till package does not let a flow set the %s" % allowed
    assert not cpk.lets_set(operation, refused), "the suite's till package lets a flow set the %s" % refused
    project.ensure_installed()


@given('the till connector package offers no stream "{stream:PText}"')
def step_till_offers_no_stream(context, stream):
    _ok(cpk.offers_no_stream(stream))
    context.connector_project.ensure_installed()


@given('the till connector package\'s stream "{stream:PText}" gives invoices {first:d} and {second:d}, invoice {test:d} '
       "marked as a test")  # fmt: skip
def step_till_gives_invoices(context, stream, first, second, test):
    _ok(cpk.offers_stream(stream))
    context.connector_project.till.holds_invoices([first, second], tests=[test])
    context.connector_project.ensure_installed()


@given('the customer\'s own loyalty connector package, which the product does not ship, offers the stream '
       '"{stream:PText}"')  # fmt: skip
def step_loyalty_offers_stream(context, stream):
    _is(stream, cpk.MEMBERS, "loyalty package's stream")
    context.connector_project.ensure_installed()


@given('"{package_version:PText}" was recorded with the till connector package {version:PVersion}')
def step_recorded_with_till(context, package_version, version):
    project = context.connector_project
    project.install_till(version)
    project.declare_invoices()
    project.write_catalog(package_version)


@given('"{package_version:PText}" has been recorded, reading the stream "{stream:PText}" and writing the operation '
       '"{operation:PText}" of the till connector package {version:PVersion}, which allows {calls:d} calls a minute')  # fmt: skip
def step_recorded_using_till(context, package_version, stream, operation, version, calls):
    _is((stream, operation), (cpk.INVOICES, cpk.PRICES), "till stream and operation")
    _is(calls, cpk.TILL_CALLS_PER_MINUTE, "till package's limit a minute")
    project = context.connector_project
    project.install_till(version)
    project.send_invoices_to_prices()
    project.write_catalog(package_version)


# -- what the developer declares --------------------------------------------------------


@when('the developer declares the dataset "{dataset:PText}" reading the stream "{stream:PText}" through the connection '
      '"{connection:PText}", and writes the catalog of "{package_version:PText}"')  # fmt: skip
def step_declares_dataset(context, dataset, stream, connection, package_version):
    project = context.connector_project
    if dataset == cpk.MEMBERS:
        _is((stream, connection), (cpk.MEMBERS, cpk.LOYALTY_CONNECTION), "loyalty stream and connection")
        project.declare_members()
    else:
        _is((dataset, stream, connection), (cpk.INVOICES, cpk.INVOICES, cpk.TILL_CONNECTION), "till dataset")
        project.declare_invoices()
    project.write_catalog(package_version)


@when('the developer declares the dataset "{dataset:PText}" reading the stream "{stream:PText}", keyed by '
      '"{key:PText}", and writes the catalog of "{package_version:PText}"')  # fmt: skip
def step_declares_dataset_keyed(context, dataset, stream, key, package_version):
    _is((dataset, stream), (cpk.INVOICES, cpk.INVOICES), "till dataset")
    context.connector_project.declare_invoices(key=key)
    context.connector_project.write_catalog(package_version)


@when('the developer declares the dataset "{dataset:PText}" reading the stream "{stream:PText}" for the report '
      '"{report:PText}", keyed by "{key:PText}", its changes found by "{change:PText}", and writes the catalog of '
      '"{package_version:PText}"')  # fmt: skip
def step_declares_general_dataset(context, dataset, stream, report, key, change, package_version):
    _is((dataset, stream), (kp.DAILY_TAKINGS, cpk.REPORT), "dataset reading the general stream")
    context.connector_project.declare_daily_takings(report, key, change)
    context.connector_project.write_catalog(package_version)


@when('the developer declares the dataset "{dataset:PText}" reading the stream "{stream:PText}" for the report '
      '"{report:PText}", its changes found by "{change:PText}", without a key')  # fmt: skip
def step_declares_general_dataset_without_key(context, dataset, stream, report, change):
    _is((dataset, stream), (kp.DAILY_TAKINGS, cpk.REPORT), "dataset reading the general stream")
    context.connector_project.declare_daily_takings(report, None, change)
    context.connector_project.load()


@when('the developer sends the dataset "{dataset:PText}" to the operation "{operation:PText}" for the sheet '
      '"{sheet:PText}", keyed by "{key:PText}", and writes the catalog of "{package_version:PText}"')  # fmt: skip
def step_sends_to_general_operation(context, dataset, operation, sheet, key, package_version):
    _is((dataset, operation), (kp.DAILY_TAKINGS, cpk.SHEET), "dataset and general operation")
    context.connector_project.send_takings_to_sheet(sheet, key)
    context.connector_project.write_catalog(package_version)


@when('the developer sends the dataset "{dataset:PText}" to the operation "{operation:PText}" through the connection '
      '"{connection:PText}", and writes the catalog of "{package_version:PText}"')  # fmt: skip
def step_sends_to_operation(context, dataset, operation, connection, package_version):
    _is((dataset, operation, connection), (cpk.INVOICES, cpk.PRICES, cpk.TILL_CONNECTION), "route")
    context.connector_project.send_invoices_to_prices()
    context.connector_project.write_catalog(package_version)


@when('the developer writes through the operation "{operation:PText}" with the {allowed:POption} "{value:PText}" and a '
      "{refused:POption} of {number:d}")  # fmt: skip
def step_writes_with_options(context, operation, allowed, value, refused, number):
    _is(operation, cpk.PRICES, "operation")
    context.connector_project.send_invoices_to_prices(options={allowed: value, refused: number})
    context.connector_project.load()


@when('the developer adds the stream "{stream:PText}" in the flow\'s own code, keyed by "{key:PText}", on the till '
      'package\'s connection "{connection:PText}", and writes the catalog of "{package_version:PText}"')  # fmt: skip
def step_adds_own_stream(context, stream, key, connection, package_version):
    _is((stream, key, connection), (kp.REFUNDS, kp.REFUND_KEY, cpk.TILL_CONNECTION), "flow's own stream")
    context.connector_project.add_own_refunds()
    context.connector_project.write_catalog(package_version)


@when('the developer builds on the stream "{stream:PText}" in the flow\'s own code to skip test invoices, and the flow '
      "reads it")  # fmt: skip
def step_builds_on_stream(context, stream):
    _is(stream, cpk.INVOICES, "till stream")
    project = context.connector_project
    project.build_on_invoices_skipping_tests()
    project.write_catalog("%s %s" % (kp.PACKAGE, kp.FIRST_VERSION))
    project.run_read()


@when('the developer installs the till connector package {version:PVersion} and records "{package_version:PText}"')
def step_installs_newer_till(context, version, package_version):
    context.connector_project.install_till(version)
    context.connector_project.write_catalog(package_version)


# -- what the catalog shows --------------------------------------------------------------


@then('the catalog shows the dataset "{dataset:PText}" reading the stream "{stream:PText}" of the till connector '
      "package")  # fmt: skip
def step_shows_reading_till_stream(context, dataset, stream):
    _ok(context.connector_project.reads_stream(dataset, stream))


@then('the catalog shows the dataset "{dataset:PText}" reading the stream "{stream:PText}" of the loyalty connector '
      "package")  # fmt: skip
def step_shows_reading_loyalty_stream(context, dataset, stream):
    _ok(context.connector_project.reads_stream(dataset, stream, package=cpk.LOYALTY_PACKAGE))


@then('the catalog shows the dataset "{dataset:PText}" reading the report "{report:PText}" through the stream '
      '"{stream:PText}" of the till connector package')  # fmt: skip
def step_shows_reading_report(context, dataset, report, stream):
    _ok(context.connector_project.reads_general(dataset, stream, {"report": report}))


@then('the catalog shows the route "{route:PText}" writing the sheet "{sheet:PText}" through the operation '
      '"{operation:PText}" of the till connector package, keyed by "{key:PText}"')  # fmt: skip
def step_shows_writing_sheet(context, route, sheet, operation, key):
    _ok(context.connector_project.writes_general(route, operation, {"sheet": sheet, "key": key}))


@then('it shows the dataset keyed by "{key:PText}", its changes found by "{change:PText}"')
def step_shows_keyed_and_change(context, key, change):
    project = context.connector_project
    _ok(project.keyed(project.full_name(project.latest_dataset), key, change))


@then('the catalog shows the dataset "{dataset:PText}" keyed by "{key:PText}"')
def step_shows_keyed(context, dataset, key):
    _ok(context.connector_project.keyed(dataset, key))


@then('the catalog shows the route "{route:PText}" writing through the operation "{operation:PText}" of the till '
      "connector package")  # fmt: skip
def step_shows_writing_operation(context, route, operation):
    _ok(context.connector_project.writes_operation(route, operation))


@then('the catalog shows the dataset "{dataset:PText}" reading the flow\'s own stream "{stream:PText}" through '
      '"{connection:PText}"')  # fmt: skip
def step_shows_own_stream(context, dataset, stream, connection):
    _ok(context.connector_project.reads_own_stream(dataset, stream, connection=connection))


@then("the till connector package installed is unchanged")
def step_till_unchanged(context):
    _ok(context.connector_project.till_unchanged())


@then('the dataset "{dataset:PText}" holds invoice {number:d} only')
def step_dataset_holds_only(context, dataset, number):
    _is(dataset, context.connector_project.full_name(cpk.INVOICES), "dataset")
    held = context.connector_project.stored_invoices()
    assert held == [str(number)], "the dataset holds the invoices %r" % held


@then('the catalog shows the dataset reading the flow\'s own "{stream:PText}", built on the till connector package\'s')
def step_shows_built_on(context, stream):
    project = context.connector_project
    _ok(project.reads_own_stream(project.full_name(cpk.INVOICES), stream, based_on=stream))


@then('"{package_version:PText}" shows the dataset "{dataset:PText}" reading the stream "{stream:PText}" of the till '
      "connector package {version:PText}")  # fmt: skip
def step_version_shows_package_version(context, package_version, dataset, stream, version):
    _, flow_version = package_version.split(" ")
    _ok(context.connector_project.reads_stream(dataset, stream, version=flow_version, package_version=version))


@then('"{package_version:PText}" still shows version {version:PVersion}')
def step_version_still_shows(context, package_version, version):
    project = context.connector_project
    _, flow_version = package_version.split(" ")
    shown = project.package_version_shown(project.full_name(cpk.INVOICES), flow_version)
    assert shown == version, "%s shows the till connector package %r" % (package_version, shown)


# -- the listing ---------------------------------------------------------------------------


@when("the operator lists the connector packages")
def step_operator_lists(context):
    context.connector_listing.list_by_command()
    context.connector_listing.open_pages()


@then('the list shows "{display:PText}" {version:PVersion}, used by "{used_by:PText}"')
def step_list_shows(context, display, version, used_by):
    _ok(context.connector_listing.lists_problem(display, version, used_by))


@then('it shows the stream "{stream:PText}", read by {reading:PReading}, and the operation "{operation:PText}", safe to '
      "repeat because it {reason:PRepeat}")  # fmt: skip
def step_shows_stream_and_operation(context, stream, reading, operation, reason):
    _ok(context.connector_listing.stream_problem(stream, reading))
    _ok(context.connector_listing.operation_problem(operation, reason))


@then("it shows a limit of {calls:d} calls a {per:PPer}")
def step_shows_limit(context, calls, per):
    _ok(context.connector_listing.limit_problem(calls, per))


# -- loading refused ---------------------------------------------------------------------


@then('loading the flow is refused, saying the operation "{operation:PText}" does not let a flow set the '
      "{option:POption}")  # fmt: skip
def step_loading_refused(context, operation, option):
    _ok(context.connector_project.refused_option(operation, option))


@then('loading the flow is refused, saying the stream "{stream:PText}" needs a key from the flow')
def step_loading_refused_needing_key(context, stream):
    _ok(context.connector_project.refused_needing("stream", stream, "key"))


@then("it says a flow can set the {option:POption}")
def step_says_settable(context, option):
    _ok(context.connector_project.refusal_says_settable(cpk.PRICES, option))


# -- the self-check of a general stream --------------------------------------------------


@given('both sides of "{name:PText}" have been set with keys the till accepts, and the till connector package offers the '
       'general stream "{stream:PText}"')  # fmt: skip
def step_both_sides_and_general_stream(context, name, stream):
    _is(name, cpk.TILL_CONNECTION, "connection")
    _ok(cpk.offers_general_stream(stream))
    context.connector_project.give_both_sides()


@then('the line for the stream "{stream:PText}" says it was not tried, because a flow names what it reads')
def step_general_stream_not_tried(context, stream):
    commands = context.connections
    _ok(commands.line_says(commands.stream_part(stream), cc.LINE_NOT_TRIED, cc.FLOW_NAMES_WHAT_IT_READS))
