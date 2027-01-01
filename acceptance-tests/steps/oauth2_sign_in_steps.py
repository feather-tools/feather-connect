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

from datetime import timedelta
from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import connection_pages as cpages
from pages import oauth2_packages as o2
from pages import oauth2_project as op
from pages import pos_program as pos
from pages.connection_token import ERP_SYSTEM, NOT_AUTHORIZED, OK, POS_SYSTEM, today_at
from support.token_address import BUSY, CLIENT_REFUSED, FORWARD, REFUSED, ROTATING, SHORT_LIVED, TURNED_DOWN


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
WRITE_SIDE_REFRESH_TOKEN = "write-side-refresh-token"  # a refresh token of the write side's own
READ_SIDE_REFRESH_TOKEN = "read-side-refresh-token"
WAITS_FOR_S = 20  # how long a run put off for a token is watched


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
    """As setup: the side set, and its sign-in refused once at its token address (in a reason the hub shows as "the
    system refused the sign-in"), as a run found it; the token address then passes calls on to POS 1's again, but the
    failure stands until the operator changes the side."""
    project = _project(context)
    project.ensure_side(side)
    project.stand_in(side).answer_as(REFUSED)
    project.run()
    project.stand_in(side).answer_as(FORWARD)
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


@given('"{package_version:AText}" has been recorded, reading bills from POS 1 through the connection "{name:AText}"')
def step_recorded_reading_pos(context, package_version, name):
    _is((package_version, name), ("%s %s" % (op.PACKAGE, op.FIRST_VERSION), o2.POS_CONNECTION), "flow package and connection")
    _project(context).ensure_recorded()


@when('the developer records "{package_version:AText}", which reads the stream "{stream:AText}" of that package '
      'through the connection "{name:AText}"')  # fmt: skip
def step_records_reading(context, package_version, stream, name):
    _is((stream, name), (o2.BILLS, o2.POS_CONNECTION), "stream and connection")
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


@when('two runs of the flow that reads the bills of "{name:AText}" end, one on each worker')
def step_two_runs_two_workers(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    for version in (op.FIRST_VERSION, op.SECOND_VERSION):
        _project(context).run(op.BILLS_FLOW, version)


@when('the operator tests the connection "{name:AText}", and then a run of the flow that reads the bills of '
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


@then("both runs read the {count:d} bills")
def step_both_runs_read_bills(context, count):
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
    calls = context.given_tokens.bills_calls()
    assert context.given_tokens.tokens_given(POS_SYSTEM) >= 1, "POS 1 gave no access token"
    assert calls and all(call["status"] == OK for call in calls), "POS 1's bills calls: %r" % calls


@then("the read was never given the client secret or the refresh token")
def step_never_given_sign_in_secrets(context):
    _ok(_project(context).never_given_problem())


@then("the run's log never shows the access token")
def step_log_never_shows_access_token(context):
    access_tokens = _project(context).access_tokens()
    assert access_tokens, "the token address gave no access token"
    places = sorted({place for value in access_tokens for place in context.connections.logs_holding(value)})
    assert not places, "the access token shows in: %s" % "; ".join(places)


# -- 2.4 renewed before it runs out, a busy token address, a replaced refresh token ---------------------------


@given('the read side of "{name:AText}" holds an access token with {minutes:d} minutes left')
def step_token_minutes_left(context, name, minutes):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).signed_in(op.READ)
    context.connection_tokens.leave_time(o2.POS_CONNECTION, op.READ, timedelta(minutes=minutes))
    context.pos_api.expire_access_tokens_now()  # so the old token, if sent, is turned down where the steps can see it
    context.given_tokens.mark(POS_SYSTEM)


@given('the read side of "{name:AText}" holds an access token with {minutes:d} minutes left, and its token address '
       "answers that it is busy")  # fmt: skip
def step_token_minutes_left_busy(context, name, minutes):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.set_side(op.READ, FORWARD)
    project.signed_in(op.READ)
    context.connection_tokens.leave_time(o2.POS_CONNECTION, op.READ, timedelta(minutes=minutes))
    project.stand_in(op.READ).answer_as(BUSY)
    context.given_tokens.mark(POS_SYSTEM)


@given('the read side of "{name:AText}" signs in at a token address that gives a new refresh token with each access '
       "token")  # fmt: skip
def step_rotating_token_address(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).set_side(op.READ, ROTATING)


@when('a run of the flow that reads the bills of "{name:AText}" ends')
def step_read_run_ends(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).ensure_side(op.READ)
    _project(context).run()


@when('two runs of the flow that reads the bills of "{name:AText}" end, the second after the first run\'s token '
      "has run out")  # fmt: skip
def step_two_runs_token_runs_out(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _ok(_project(context).read_problem(_project(context).run()))
    context.connection_tokens.leave_time(o2.POS_CONNECTION, op.READ, timedelta(seconds=-1))
    _project(context).run()


@then("the run read the {count:d} bills with a new access token")
def step_read_with_new_token(context, count):
    _ok(_project(context).read_problem(_last_run(context), count))
    given_ = context.given_tokens.token_calls(POS_SYSTEM)
    assert context.given_tokens.tokens_given(POS_SYSTEM) == 1, "POS 1's token calls since the token was left: %r" % given_


@then("the read never sent the old one")
def step_never_sent_old_token(context):
    turned_down = [call for call in context.given_tokens.bills_calls() if call["status"] == NOT_AUTHORIZED]
    assert not turned_down, "POS 1 turned down a token the read sent: %r" % turned_down


@then("the run read the {count:d} bills with the token it held")
def step_read_with_held_token(context, count):
    _ok(_project(context).read_problem(_last_run(context), count))
    given_ = context.given_tokens.token_calls(POS_SYSTEM)
    assert context.given_tokens.tokens_given(POS_SYSTEM) == 0, "POS 1 gave a new token: %r" % given_


@then('the connection "{name:AText}" doesn\'t show the read side\'s sign-in as failed')
@then('the connection "{name:AText}" no longer shows the read side\'s sign-in as failed')
def step_sign_in_not_failed(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _ok(context.connections.sign_in_not_failed(name, op.READ))


@then("the second run signed in with the refresh token the first sign-in was given")
@then("the run signed in with the refresh token the first sign-in was given")
def step_signed_in_with_rotated(context):
    stand_in = _project(context).stand_in(op.READ)
    given_, calls = stand_in.refresh_tokens_given(), stand_in.token_calls()
    assert given_ and len(calls) >= 2, "the token address gave no new refresh token, or was called once: %r" % calls
    sent = calls[-1].form.get("refresh_token")
    assert sent == given_[0], "the last sign-in sent another refresh token than the first sign-in was given"


@then('the connection "{name:AText}" still shows the read side\'s refresh token as set, never its value')
def step_refresh_token_still_set(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    secrets = _project(context).sign_in_secrets()
    _ok(context.connections.side_secret_without_values(name, op.READ, o2.REFRESH_TOKEN_NAME, secrets))


# -- 2.5 a token turned down gets one more try ----------------------------------------------------------------


@given('the {side:ASide} side of "{name:AText}" holds an access token, and a test has made every access token of POS 1 '
       "expire now")  # fmt: skip
def step_token_then_expired(context, side, name):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.signed_in(side)
    context.pos_api.expire_access_tokens_now()


@given('the read side of "{name:AText}" signs in at a token address whose access tokens POS 1 always turns down')
def step_turned_down_tokens(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).set_side(op.READ, TURNED_DOWN)


@when('a run of the flow that sends the price {price:AMoney} of "{sku:AText}" through the write side of "{name:AText}" '
      "ends")  # fmt: skip
def step_price_run_ends(context, price, sku, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).send_price(sku, "%s" % price)
    _project(context).deliveries()


@then("the run read the {count:d} bills")
def step_run_read_bills(context, count):
    _ok(_project(context).read_problem(_last_run(context), count))


@then("the read spent no try")
def step_read_spent_no_try(context):
    _ok(_project(context).tries_spent_problem(_last_run(context)))


@then('POS 1 was sent the price {price:AMoney} for "{sku:AText}" once')
def step_pos_sent_price_once(context, price, sku):
    _project(context).deliveries()
    sent = context.pos_api.prices_sent_for(sku)
    kept = context.given_tokens.prices_kept(sku)
    assert sent == [price], "POS 1 holds these prices for %s: %r" % (sku, sent)
    assert kept == 1, "POS 1 kept a price of %s %d times" % (sku, kept)


@then("the delivery spent no try")
def step_delivery_spent_no_try(context):
    _ok(_project(context).delivery_tries_problem())


@then('the read fails with "{message:AText}"')
def step_read_fails_with(context, message):
    _ok(_project(context).failed_problem(_last_run(context), message))


@then("a second run within {minutes:d} minutes fails the same way without calling POS 1")
def step_second_run_fails_same(context, minutes):
    project = _project(context)
    context.given_tokens.mark(POS_SYSTEM)
    run_id = project.run()
    _ok(project.failed_problem(run_id, "the system refused the sign-in: check the connection's client details"))
    calls = context.given_tokens.calls_since_mark(POS_SYSTEM)
    assert not calls, "the second run called POS 1: %r" % calls


# -- 2.6 a failed sign-in, the next try, the reason named, the audit log ---------------------------------------


@given('a test has switched on the refresh token being refused, for every call of POS 1, and the read side of '
       '"{name:AText}" holds no access token')  # fmt: skip
def step_refresh_refused_no_token(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.ensure_side(op.READ)
    context.pos_api.switch_on(REFUSED_REFRESH_TOKEN)
    holds = context.connection_tokens.holds_good_token(o2.POS_CONNECTION, op.READ)
    assert holds is not None, "the read side of %s holds an access token" % name


@given('the read side of "{name:AText}" failed its sign-in {minutes:d} minutes ago')
def step_failed_minutes_ago(context, name, minutes):
    _is(name, o2.POS_CONNECTION, "connection")
    _fail_sign_in(context)
    context.connection_tokens.move_back(o2.POS_CONNECTION, op.READ, minutes)
    context.given_tokens.mark(POS_SYSTEM)


@given('the read side of "{name:AText}" signs in at a token address that refuses its client as unknown')
def step_client_refused(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).set_side(op.READ, CLIENT_REFUSED)


@then("POS 1 was asked for its bills no time")
def step_no_bills_call(context):
    calls = context.given_tokens.bills_calls()
    assert not calls, "POS 1 was asked for its bills: %r" % calls


@then("POS 1 was asked for no new token")
def step_no_new_token(context):
    calls = context.given_tokens.token_calls(POS_SYSTEM)
    assert not calls, "POS 1 was asked for a token: %r" % calls


@then("a run {minutes:d} minutes later asks POS 1 for a token again")
def step_run_later_asks_again(context, minutes):
    context.connection_tokens.move_back(o2.POS_CONNECTION, op.READ, minutes)
    context.given_tokens.mark(POS_SYSTEM)
    _project(context).run()
    calls = context.given_tokens.token_calls(POS_SYSTEM)
    assert calls, "the run %d minutes later did not ask POS 1 for a token" % minutes


@then('the audit log shows the read side of "{name:AText}" failed its sign-in, its refresh token not accepted')
def step_audit_shows_failure(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _ok(_project(context).audit_failure_problem(op.READ))


@then("the audit record holds no token or secret")
def step_audit_holds_no_secret(context):
    _ok(_project(context).audit_holds_secret_problem(_project(context).access_tokens()))


# -- 2.7 at most 5 token calls in 10 minutes; short-lived tokens --------------------------------------------------


@given('the token address of the read side of "{name:AText}" was called {calls:d} times from {first:AClock} to '
       "{last:AClock}, each answering that it is busy, and the side holds no good token")  # fmt: skip
def step_called_busy(context, name, calls, first, last):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.set_side(op.READ, BUSY)
    project.test()  # the side's token row, made at its first sign-in
    step = _minutes(first, last) / (calls - 1) if calls > 1 else 0
    context.busy_calls_at = [_minutes("00:00", first) + round(step * each) for each in range(calls)]


@when('a run of the flow that reads the bills of "{name:AText}" starts at {start:AClock}')
def step_read_run_starts_at(context, name, start):
    _is(name, o2.POS_CONNECTION, "connection")
    project, tokens = _project(context), context.connection_tokens
    start_minute = _minutes("00:00", start)
    tokens.called_busy(o2.POS_CONNECTION, op.READ, [start_minute - at for at in context.busy_calls_at])
    context.run_started_at, context.start_minute = tokens.now(), start_minute
    context.token_calls_before = len(project.stand_in(op.READ).token_calls())
    run_id = project.queue(op.BILLS_FLOW)
    project.wait_until_rescheduled(run_id, WAITS_FOR_S)


@then("the token address is not called again, and the read is put off until {until:AClock}")
def step_not_called_put_off(context, until):
    calls = _project(context).stand_in(op.READ).token_calls()
    assert len(calls) == context.token_calls_before, "the token address was called again: %r" % calls
    earliest = context.run_started_at + timedelta(minutes=_minutes("00:00", until) - context.start_minute)
    _ok(_project(context).waits_until_problem(_last_run(context), earliest))


@then("the read spends no try")
def step_spends_no_try(context):
    _ok(_project(context).spent_no_try_problem(_last_run(context)))


@given('the read side of "{name:AText}" signs in at a token address that gives access tokens lasting {seconds:d} '
       "seconds")  # fmt: skip
def step_short_lived(context, name, seconds):
    _is(name, o2.POS_CONNECTION, "connection")
    _is(seconds, 300, "tokens' lifetime")
    _project(context).set_side(op.READ, SHORT_LIVED)


# -- 2.8 the secrets only to the token address over https; the token only to the base address -----------------------


@given('the server is not set up for development, and the token address of the read side of "{name:AText}" is a '
       "plain http address")  # fmt: skip
def step_not_for_development(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).refuse_http()
    _project(context).ensure_side(op.READ)  # its token address, of the scenario's own, is plain http


@given('the read side of "{name:AText}" holds an access token, and the package\'s code asks for a page at an address '
       "other than the side's base address")  # fmt: skip
def step_asks_elsewhere(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.signed_in(op.READ)
    project.notes.ask_elsewhere(project.elsewhere().page_address())


@then("nothing was sent to the token address")
def step_nothing_to_token_address(context):
    calls = _project(context).stand_in(op.READ).token_calls() + context.given_tokens.token_calls(POS_SYSTEM)
    assert not calls, "the token address was called: %r" % calls


@then("the read fails, saying a signed-in call may go only to the side's base address")
def step_read_fails_other_address(context):
    _ok(_project(context).failed_problem(_last_run(context), "a signed-in call may go only to the side's base address"))


@then("nothing was sent to the other address")
def step_nothing_elsewhere(context):
    calls = _project(context).elsewhere().calls()
    assert not calls, "the other address was sent: %r" % calls


# -- 2.9 the connection's page shows each side's sign-in --------------------------------------------------------------


@given('the read side of "{name:AText}" holds an access token good until {until:AClock}, and the write side\'s last '
       "sign-in was refused at {refused:AClock}")  # fmt: skip
def step_one_signed_in_one_failed(context, name, until, refused):
    _is(name, o2.POS_CONNECTION, "connection")
    project, tokens = _project(context), context.connection_tokens
    project.ensure_side(op.READ)
    project.set_side(op.WRITE, REFUSED, refresh_token=WRITE_SIDE_REFRESH_TOKEN)
    project.test()  # signs each side in: the read side gets a token, the write side's sign-in is refused
    _ok(tokens.holds_good_token(o2.POS_CONNECTION, op.READ))
    _ok(tokens.has_failed(o2.POS_CONNECTION, op.WRITE))
    now = tokens.now()
    tokens.expire_at(o2.POS_CONNECTION, op.READ, today_at(until, after=now))
    tokens.failed_at(o2.POS_CONNECTION, op.WRITE, today_at(refused, before=now))


@when('the operator opens the connection "{name:AText}"')
def step_opens_connection(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _open_connection_page(context, name)


@then("its page shows the read side signed in until {until:AClock}")
def step_page_signed_in_until(context, until):
    _ok(context.connection_page.signed_in_until_problem(op.READ, until))


@then("it shows the write side's sign-in failed at {refused:AClock}, the system having refused the sign-in")
def step_page_write_side_failed(context, refused):
    _ok(context.connection_page.sign_in_failed_problem(op.WRITE, refused, "the system refused the sign-in"))


# -- 2.10 the operator's edits of a side ---------------------------------------------------------------------------


@given('the read side of "{name:AText}" has failed its sign-in')
def step_has_failed(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _fail_sign_in(context)


@given('the read side of "{name:AText}" signs in at a token address that gives a new refresh token with each access '
       "token, and has signed in once")  # fmt: skip
def step_rotating_signed_in_once(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.set_side(op.READ, ROTATING)
    _ok(project.read_problem(project.run()))


@given('the operator has set the read side\'s refresh token of "{name:AText}"')
def step_read_side_refresh_token_set(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).ensure_side(op.READ)


@when('the operator replaces the read side\'s client secret with one POS 1 accepts, giving the reason "{reason:AText}"')
def step_replaces_client_secret(context, reason):
    result = _project(context).set_side_secret(op.READ, o2.CLIENT_SECRET_NAME, NEW_CLIENT_SECRET, reason)
    assert result.ended_well(), "replacing the client secret did not work: %r" % result


@when('the operator replaces the read side\'s client secret, and a run of the flow that reads the bills of '
      '"{name:AText}" ends')  # fmt: skip
def step_replaces_client_secret_then_read(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    result = _project(context).set_side_secret(op.READ, o2.CLIENT_SECRET_NAME, NEW_CLIENT_SECRET, SECRET_REASON)
    assert result.ended_well(), "replacing the client secret did not work: %r" % result
    _project(context).run()


@when('the operator changes the read side\'s token address, giving the reason "{reason:AText}"')
def step_changes_token_address(context, reason):
    project = _project(context)
    result = project.set_side_setting(op.READ, o2.TOKEN_URL, project.elsewhere().address(), reason)
    assert result.ended_well(), "changing the token address did not work: %r" % result


@when('the operator sets the write side\'s refresh token of "{name:AText}" to the same value')
def step_sets_same_refresh_token(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    context.refresh_token_result = _project(context).set_side_secret(
        op.WRITE, o2.REFRESH_TOKEN_NAME, pos.REFRESH_TOKEN, SECRET_REASON)  # fmt: skip


@then('the next run of the flow that reads the bills of "{name:AText}" reads the {count:d} bills')
def step_next_run_reads(context, name, count):
    _is(name, o2.POS_CONNECTION, "connection")
    _ok(_project(context).read_problem(_project(context).run(), count))


@then('the connection "{name:AText}" shows the read side\'s client secret and refresh token as not set')
def step_secrets_not_set(context, name):
    for secret in (o2.CLIENT_SECRET_NAME, o2.REFRESH_TOKEN_NAME):
        _ok(context.connections.shows_side_secret(name, op.READ, secret, is_set=False))


@then('the next run of the flow that reads the bills of "{name:AText}" fails before any call with "{message:AText}"')
def step_next_run_fails_before_any_call(context, name, message):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    context.given_tokens.mark(POS_SYSTEM)
    _ok(project.failed_problem(project.run(), message))
    calls = context.given_tokens.calls_since_mark(POS_SYSTEM) + project.stand_in(op.READ).calls()
    calls += project.elsewhere().calls()
    assert not calls, "the run made a call: %r" % calls


@then('it is refused, saying that refresh token is already used by the read side of "{name:AText}"')
def step_refresh_token_refused(context, name):
    result = context.refresh_token_result
    said = (result.output + result.errors).lower()
    refused = not result.ended_well() and all(words in said for words in ("already used by the read side", name))
    assert refused, "expected the refresh token refused as already used by the read side of %s: %r" % (name, result)


@then("the write side's refresh token stays not set")
def step_write_refresh_token_not_set(context):
    _ok(context.connections.shows_side_secret(o2.POS_CONNECTION, op.WRITE, o2.REFRESH_TOKEN_NAME, is_set=False))


# -- a secret's form open while an address changes (openspec/changes/refuse-stale-secret-form) ----------------------

READ_CLIENT_SECRET = "%s.%s" % (op.READ, o2.CLIENT_SECRET_NAME)
READ_TOKEN_URL = "%s.%s" % (op.READ, o2.TOKEN_URL)


@given('the read side\'s client secret of "{name:AText}" is not set, and an operator has opened the form to set it')
def step_secret_form_open(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    _project(context).ensure_recorded()
    page = _open_connection_page(context, name)
    _ok(page.shows_secret_problem(READ_CLIENT_SECRET, cpages.SECRET_NOT_SET))
    page.start_set_secret(name, READ_CLIENT_SECRET)


@given('another operator has changed the read side\'s token address, giving the reason "{reason:AText}"')
def step_another_changed_token_address(context, reason):
    step_changes_token_address(context, reason)


@when('the first operator saves the client secret, giving the reason "{reason:AText}"')
def step_saves_client_secret(context, reason):
    context.connection_page.save_secret(READ_CLIENT_SECRET, NEW_CLIENT_SECRET, reason)


@then("the page says the addresses of the read side were changed by someone else, and to check them and enter the "
      "secret again")  # fmt: skip
def step_page_says_addresses_changed(context):
    _ok(context.connection_page.refused_as_addresses_changed(op.READ))


@then("the page shows the new token address")
def step_page_shows_new_token_address(context):
    _ok(context.connection_page.shows_field_problem(READ_TOKEN_URL, _project(context).elsewhere().address()))


@then("the read side's client secret stays not set")
def step_read_client_secret_not_set(context):
    _ok(context.connections.shows_side_secret(o2.POS_CONNECTION, op.READ, o2.CLIENT_SECRET_NAME, is_set=False))


# -- 2.12 both sides with one client id ----------------------------------------------------------------------------


@given('both sides of "{name:AText}" have been set with the same client id, each with its own refresh token POS 1 '
       "accepts")  # fmt: skip
def step_both_sides_one_client_id(context, name):
    _is(name, o2.POS_CONNECTION, "connection")
    project = _project(context)
    project.set_side(op.READ, FORWARD, refresh_token=READ_SIDE_REFRESH_TOKEN)
    project.set_side(op.WRITE, FORWARD, refresh_token=WRITE_SIDE_REFRESH_TOKEN)
