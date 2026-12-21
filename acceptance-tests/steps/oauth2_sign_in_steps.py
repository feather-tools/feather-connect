"""Steps of the oauth2-sign-in capability (openspec/changes/oauth2-tokens), and of the connections
scenarios of a connection that signs in with OAuth2.

The connector packages that sign in to POS 1 and ERP 1 and the flow package "shop-flows" are
pages/oauth2_project.py's; the sides' token rows and what the simulated systems gave are
pages/connection_token.py's; a token address of the scenario's own is support/token_address.py.
"POS 1" is the scenario's simulator, driven by a test through pages/pos_control_api.py.

Four step texts are shared with other capabilities, defined once elsewhere and handed to the
same page objects when they name this project's connection: 'the developer records "..."'
(catalog_and_settings_steps.py), 'the operator tests the connection "..."' (connections_steps.py),
'the test says OK with a warning that writes are not separated from reads'
(connection_sides_steps.py), and 'a test has switched on ..., for every call of POS 1'
(pos_steps.py).

The scenario's clock times ("10:00", "11:40") are set as time passing would set them: the side's
times moved back, or set to that time of the day (pages/connection_token.py). Every quoted value
is an AText: text with no quote in it; a side is an ASide."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import connection_pages as cpages
from pages import oauth2_packages as o2
from pages import oauth2_project as op
from pages.connection_token import ERP_SYSTEM, OK, POS_SYSTEM


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"read|write")
def _side(text):
    """A connection's side."""
    return text


@parse.with_pattern(r"\d{2}:\d{2}")
def _clock(text):
    """A time of the day, as the words give it: "10:05"."""
    return text


@parse.with_pattern(r"\d+\.\d{2}")
def _money(text):
    """An amount, as the words give it: "135.00"."""
    return Decimal(text)


register_type(AText=_text, ASide=_side, AClock=_clock, AMoney=_money)

REFUSED_REFRESH_TOKEN = "the refresh token being refused"  # POS 1's failure scenario, by the spec's words
NEW_CLIENT_SECRET = "acceptance-secret-renewed"  # what an operator replaces a client secret with; POS 1 takes any
SECRET_REASON = "a new client secret"  # the reason an operator gives when the words give none
WRITE_SIDE_REFRESH_TOKEN = "1000.write-side-refresh-token"  # a refresh token of the write side's own
READ_SIDE_REFRESH_TOKEN = "1000.read-side-refresh-token"
WAITS_FOR_S = 20  # how long a run that waits for a token is watched


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given_, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given_ == expected, "the suite's %s is %r, not %r" % (what, expected, given_)


def _minutes(first, last):
    """The minutes from one time of the day to a later one: ("10:00", "10:04") -> 4."""
    (h1, m1), (h2, m2) = ((int(part) for part in each.split(":")) for each in (first, last))
    return (h2 * 60 + m2) - (h1 * 60 + m1)


def _project(context):
    return context.oauth2_project


def _last_run(context):
    return _project(context).runs[-1]


def _fail_sign_in(context, side=op.READ):
    """As setup: the side set, and its sign-in refused once by POS 1, as a run found it; POS 1 then takes the refresh
    token again, but the failure stands until the operator changes the side."""
    project = _project(context)
    project.ensure_side(side)
    context.pos_api.switch_on(REFUSED_REFRESH_TOKEN)
    project.run()
    context.pos_api.switch_off(REFUSED_REFRESH_TOKEN)
    _ok(context.connection_tokens.has_failed(o2.POS_CONNECTION, side))


def _open_connection_page(context, name=o2.POS_CONNECTION):
    """The operator's browser on the connection's page, signed in to the dashboard first, unless it is."""
    if context.world.pages.get(cpages.world.THE_USER) is None:
        context.dashboard.sign_in_operator()
    context.connection_page.open(name)
    return context.connection_page


# -- 2.1 how a package says its connection signs in, and the refusals -------------------------------------


@given("a connector package whose connection signs in to POS 1 with a refresh token, sending the access token as "
       "POS 1 asks")  # fmt: skip
def step_package_as_pos_asks(context):
    _project(context).describe_package(o2.AS_POS_ASKS)


@given("a connector package whose connection signs in to POS 1 with a refresh token, its client secret declared as a "
       "plain setting")  # fmt: skip
def step_package_plain_client_secret(context):
    _project(context).describe_package(o2.PLAIN_CLIENT_SECRET)


@given("a connector package whose connection signs in to POS 1 and also declares a secret named for the access token")
def step_package_own_access_token(context):
    _project(context).describe_package(o2.OWN_ACCESS_TOKEN)


@given('"{package_version:AText}" has been recorded, reading invoices from POS 1 through the connection "{name:AText}"')
def step_recorded_reading_pos(context, package_version, name):
    _is((package_version, name), ("%s %s" % (op.PACKAGE, op.FIRST_VERSION), o2.POS_CONNECTION), "flow package and connection")
    _project(context).ensure_recorded()


@when('the developer records "{package_version:AText}", which reads the stream "{stream:AText}" of that package '
      'through the connection "{name:AText}"')  # fmt: skip
def step_records_reading(context, package_version, stream, name):
    _is((stream, name), (o2.INVOICES, o2.POS_CONNECTION), "stream and connection")
    _project(context).record(package_version)


@when('the developer records "{package_version:AText}", whose package signs in to "{name:AText}" at another token '
      "address")  # fmt: skip
def step_records_other_way(context, package_version, name):
    _is((package_version, name), ("%s %s" % (op.OTHER_PACKAGE, op.FIRST_VERSION), o2.POS_CONNECTION),
        "second flow package and connection")  # fmt: skip
    _project(context).record(package_version)


@then('the catalog shows that "{name:AText}" signs in with a refresh token, at the token address its settings give')
def step_catalog_shows_sign_in(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _ok(_project(context).shows_sign_in(o2.REFRESH_GRANT))


@then('recording "{package_version:AText}" is refused, saying the client secret of the sign-in must be a secret')
def step_refused_plain_secret(context, package_version):
    _ok(_project(context).refused_saying("the client secret of the sign-in must be a secret"))


@then('recording "{package_version:AText}" is refused, saying the access token is the hub\'s to give and can\'t be '
      "declared")  # fmt: skip
def step_refused_own_access_token(context, package_version):
    _ok(_project(context).refused_saying("the access token is the hub's to give and can't be declared"))


@then('recording "{package_version:AText}" is refused, saying "{name:AText}" already signs in another way in '
      '"{other:AText}"')  # fmt: skip
def step_refused_other_way(context, package_version, name, other):
    _ok(_project(context).refused_saying(name, "already signs in another way", other))


# -- 2.2 one sign-in shared by every worker -----------------------------------------------------------------


@given('the operator has set the read side of "{name:AText}" with the client details and refresh token POS 1 accepts, '
       "and two workers are running")  # fmt: skip
def step_read_side_two_workers(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.ensure_recorded(op.FIRST_VERSION, op.SECOND_VERSION)
    project.ensure_side(op.READ)
    for version in (op.FIRST_VERSION, op.SECOND_VERSION):
        project.start_worker(version)


@given('only the read side of "{name:AText}" has been set, with the client details and refresh token POS 1 accepts')
@given('the operator has set the read side of "{name:AText}" with the client details and refresh token POS 1 accepts')
def step_read_side_set(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).ensure_side(op.READ)


@given('a connector package whose connection signs in to ERP 1 with its client details, and the operator has set the '
       'read side of "{name:AText}" with them')  # fmt: skip
def step_erp_read_side(context, name):
    _is(name, o2.ERP_CONNECTION, "connection")
    _project(context).set_erp_read_side()


@when('two runs of the flow that reads the invoices of "{name:AText}" end, one on each worker')
def step_two_runs_two_workers(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    for version in (op.FIRST_VERSION, op.SECOND_VERSION):
        _project(context).run(op.INVOICES_FLOW, version)


@when('the operator tests the connection "{name:AText}", and then a run of the flow that reads the invoices of '
      '"{other:AText}" ends')  # fmt: skip
def step_test_then_read(context, name, other):
    _is((name, other), (o2.POS_CONNECTION, o2.POS_CONNECTION), "connections")
    _project(context).test()
    _project(context).run()


@when('two runs of the flow that reads the prices of "{name:AText}" end')
def step_two_erp_runs(context, name):
    _is(name, o2.ERP_CONNECTION, "connection")
    for _run in range(2):
        _project(context).run(op.ERP_PRICES_FLOW)


@then("both runs read the {count:d} invoices")
def step_both_runs_read_invoices(context, count):
    for run_id in _project(context).runs[-2:]:
        _ok(_project(context).read_problem(run_id, count))


@then("both runs read the prices")
def step_both_runs_read_prices(context):
    held = _project(context).erp_prices_held()
    for run_id in _project(context).runs[-2:]:
        _ok(_project(context).read_problem(run_id, held))


@then("POS 1 gave one access token")
def step_pos_gave_one(context):
    given_ = context.given_tokens.token_calls(POS_SYSTEM)
    assert context.given_tokens.tokens_given(POS_SYSTEM) == 1, "POS 1's token calls: %r" % given_


@then("ERP 1 signed the program in once")
def step_erp_signed_in_once(context):
    given_ = context.given_tokens.token_calls(ERP_SYSTEM)
    assert context.given_tokens.tokens_given(ERP_SYSTEM) == 1, "ERP 1's token calls: %r" % given_


@then("the test says OK, with the read side signed in and the write side not configured")
def step_test_ok_read_side_signed_in(context):
    commands = context.connections
    lines = {commands.side_part(op.READ): "ok", commands.side_part(op.WRITE): "not configured"}
    _ok(commands.test_said_ok_with(lines))


# -- 2.3 the access token only, and no token in plain --------------------------------------------------------


@given('the read side of "{name:AText}" has signed in')
def step_has_signed_in(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).signed_in(op.READ)


@when("someone reads the server's database")
def step_reads_database(context):
    context.database_scan_meant = True


@then('neither the access token nor the refresh token of "{name:AText}" can be found in it in plain')
def step_no_token_in_plain(context, name):
    assert getattr(context, "database_scan_meant", False), "no one has read the database"
    access_tokens = _project(context).access_tokens()
    assert access_tokens, "the token address gave no access token"
    places = [place for value in [*access_tokens, *_project(context).sign_in_secrets()]
              for place in context.connections.database_places_holding(value)]  # fmt: skip
    assert not places, "a token of %s is found in plain in: %s" % (name, "; ".join(places))


@then("the read held an access token from POS 1")
def step_read_held_token(context):
    _ok(_project(context).read_problem(_last_run(context)))
    calls = context.given_tokens.invoices_calls()
    assert context.given_tokens.tokens_given(POS_SYSTEM) >= 1, "POS 1 gave no access token"
    assert calls and all(call["status"] == OK for call in calls), "POS 1's invoices calls: %r" % calls


@then("the read was never given the client secret or the refresh token")
def step_never_given_sign_in_secrets(context):
    _ok(_project(context).never_given_problem())


@then("the run's log shows the access token only masked")
def step_log_masks_access_token(context):
    access_tokens = _project(context).access_tokens()
    assert access_tokens, "the token address gave no access token"
    output = context.workers.output()
    places = ["the worker's output" for value in access_tokens if value in output]
    places += [place for value in access_tokens for place in context.connections.places_holding(value)]
    places += [place for value in access_tokens for place in context.connections.database_places_holding(value)]
    assert not places, "the access token is held in plain in: %s" % "; ".join(places)
