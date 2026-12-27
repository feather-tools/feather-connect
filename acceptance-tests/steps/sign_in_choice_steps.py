"""Steps of the sign-in-choice capability, and of the connections scenario of a side whose sign-in an
operator chose: the shop's web API (support/json_shop.py), read and written by the flow package
"shop-flows" through the connection "shop-api" (pages/http_project.py), and how each of its sides
signs in, chosen on the connection's page (pages/sign_in_card.py) or with `fcon connections`.

What the words leave out is the suite's: the shop takes the kind the operator has chosen, with the
values the operator gives, and holds the orders 1001 and 1002.

Every quoted value is an HText: text with no quote in it. A kind of sign-in as the words name it is an
HKind, a connection's side an HSide."""

import base64
import json
from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import connection_pages as cpages
from pages import http_project as hp
from pages import sign_in_card as card
from pages.run_monitoring import run_path
from support import json_shop as shop_api
from support import stack

FIRST_REASON = "first setup"  # the reason an operator gives on the page when the words give none
PLAIN_ADDRESS = "http://shop.example.test/v2"  # an address of a shop that is never called
REPEATS_THE_KEY = "the price is refused for the key %s"  # what the shop says of a price, the key it was sent in it
REFUSED_PRICE = ("TEA-001", Decimal("95.00"))


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern("|".join(hp.KINDS))
def _kind(text):
    """A kind of sign-in, as the words name it: the option the operator chooses."""
    return hp.KINDS[text]


@parse.with_pattern(r"read|write")
def _side(text):
    """A connection's side."""
    return text


register_type(HText=_text, HKind=_kind, HSide=_side)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given_, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given_ == expected, "the suite's %s is %r, not %r" % (what, expected, given_)


def _shop_has_orders(project):
    """The shop holds the scenarios' two orders, unless it holds some."""
    if not project.shop.orders:
        project.shop.holds_orders(shop_api.order(1001), shop_api.order(1002))


def _has_chosen(context, kind, name, side=hp.READ, **given_values):
    """As setup: the shop takes `kind`, and the operator has chosen it for the side, with those values."""
    _is(name, hp.CONNECTION, "connection")
    project = context.http_project
    _shop_has_orders(project)
    if side == hp.WRITE:
        project.declare_prices_route()
    project.shop_takes(kind)
    project.choose(side, kind, **given_values)


def _card(context):
    """The connection's page, the operator signed in to the dashboard first, unless they are."""
    if context.world.pages.get(cpages.world.THE_USER) is None:
        context.dashboard.sign_in_operator()
    return context.sign_in_card


def _signed_in_with_key(project):
    """Why a run of the flow did not succeed with the shop's key in its header on every call, if it did not."""
    before = len(project.shop.calls())
    problem = project.run_well()
    if problem is not None:
        return problem
    calls = project.shop.calls()[before:]
    sent = [call for call in calls if call.headers.get(hp.DEFAULT_HEADER.lower()) == hp.SHOP_KEY]
    return None if calls and sent == calls else "the shop got these calls, %d of them with its key: %r" % (len(sent), calls)


# -- the package, the server and the shop ------------------------------------------------------


@given('"{package_version:HText}" has been recorded, reading orders through the connection "{name:HText}"')
def step_recorded_reading_orders(context, package_version, name):
    _is((package_version, name), ("%s %s" % (hp.PACKAGE, hp.FIRST_VERSION), hp.CONNECTION), "flow package and connection")
    context.http_project.record()


@given("the server is not set up for development")
def step_not_for_development(context):
    for setting, value in stack.SIGN_IN_HTTP_REFUSED.items():
        context.world.name_in_settings(setting, value)


@given("the shop's API holds the orders {first:d} and {second:d}, and takes {kind:HKind}")
def step_shop_holds_and_takes(context, first, second, kind):
    context.http_project.shop.holds_orders(shop_api.order(first), shop_api.order(second))
    context.http_project.shop_takes(kind)


@given("the shop's API sends the call for its orders on to another address")
def step_shop_redirects(context):
    project = context.http_project
    project.shop.orders_moved_to = project.other_shop.address()


@given("the shop's API refuses a price with a message that repeats the key it was sent")
def step_shop_repeats_key(context):
    header = hp.DEFAULT_HEADER.lower()
    context.http_project.shop.refuses_price = lambda _price, headers: REPEATS_THE_KEY % headers.get(header)


@given("a connector package that offers an API key, its key declared as a plain setting")
def step_own_connector_plain_key(context):
    context.http_project.use_own_connector()


# -- a side as the operator has set it ----------------------------------------------------------


@given('the operator has chosen {kind:HKind} for the {side:HSide} side of "{name:HText}"')
def step_has_chosen(context, kind, side, name):
    _has_chosen(context, kind, name, side)


@given('the operator has chosen {kind:HKind} for the read side of "{name:HText}", with the values the shop accepts')
def step_has_chosen_accepted(context, kind, name):
    _has_chosen(context, kind, name)


@given('the operator has chosen an API key for the read side of "{name:HText}", with the shop\'s address and key')
def step_has_chosen_address_and_key(context, name):
    _has_chosen(context, hp.API_KEY, name)


@given('the operator has chosen an API key for the read side of "{name:HText}", with the header "{header:HText}" and '
       "the shop's key")  # fmt: skip
def step_has_chosen_header(context, name, header):
    _has_chosen(context, hp.API_KEY, name, header=header)


@given('the operator has chosen an API key for the read side of "{name:HText}", with a key the shop refuses')
def step_has_chosen_refused_key(context, name):
    _has_chosen(context, hp.API_KEY, name, key=hp.REFUSED_KEY)


@given('the operator has chosen an API key for the read side of "{name:HText}" with the command line, and set its '
       "address and not its key")  # fmt: skip
def step_has_chosen_without_key(context, name):
    _has_chosen(context, hp.API_KEY, name, key=None)


# -- what the operator does ------------------------------------------------------------------------


@when('the operator chooses an API key for the read side of "{name:HText}", with the shop\'s address, the header '
      '"{header:HText}", the shop\'s key and the reason "{reason:HText}"')  # fmt: skip
def step_chooses_key(context, name, header, reason):
    page = _card(context)
    page.choose_key(name, hp.READ, context.http_project.shop.address(), hp.SHOP_KEY, reason, header=header)
    _ok(page.saved_problem(hp.READ))


@when('the operator picks a user and password for the read side of "{name:HText}"')
def step_picks_password(context, name):
    page = _card(context)
    page.open_form(name, hp.READ)
    page.pick(hp.PASSWORD)


@when('the operator chooses an API key for the read side of "{name:HText}", typing no key')
def step_chooses_no_key(context, name):
    address = context.http_project.shop.address()
    _card(context).choose_key(name, hp.READ, address, None, FIRST_REASON, header=hp.DEFAULT_HEADER)


@when('the operator chooses an API key for the read side of "{name:HText}" at a plain http address')
def step_chooses_plain_http(context, name):
    context.http_project.record()
    _card(context).choose_key(name, hp.READ, PLAIN_ADDRESS, hp.SHOP_KEY, FIRST_REASON, header=hp.DEFAULT_HEADER)


@when('the operator changes the header to "{header:HText}", typing no key, giving the reason "{reason:HText}"')
def step_changes_header(context, header, reason):
    page = _card(context)
    page.choose_key(hp.CONNECTION, hp.READ, None, None, reason, header=header)
    _ok(page.saved_problem(hp.READ))


@when("the operator changes the address on the page to another shop's, typing no key, giving the reason "
      '"{reason:HText}"')  # fmt: skip
def step_changes_address_on_page(context, reason):
    _card(context).choose_key(hp.CONNECTION, hp.READ, context.http_project.other_shop.address(), None, reason)


@when("the operator changes the address with the command line to another shop's, giving the reason \"{reason:HText}\"")
def step_changes_address_by_command(context, reason):
    address = context.http_project.other_shop.address()
    result = context.connections.set_side_setting(hp.CONNECTION, hp.READ, hp.BASE_URL, address, reason=reason)
    assert result.ended_well(), "the address was not changed: %r" % result


@when('the operator chooses a user and password for it, giving the reason "{reason:HText}"')
def step_chooses_password(context, reason):
    page = _card(context)
    page.choose_password(hp.CONNECTION, hp.READ, hp.SHOP_USER, hp.SHOP_PASSWORD, reason)
    _ok(page.saved_problem(hp.READ))


@when('the operator sets the read side\'s API key with the command line, giving the reason "{reason:HText}"')
def step_sets_key_by_command(context, reason):
    result = context.connections.set_side_secret(hp.CONNECTION, hp.READ, hp.KEY_SECRET, hp.SHOP_KEY, reason=reason)
    assert result.ended_well(), "the API key was not set: %r" % result


# -- what the developer and the flow do ----------------------------------------------------------------


@when('the developer records "{package_version:HText}", which reads orders through that package')
def step_records_own_connector(context, package_version):
    _is(package_version, "%s %s" % (hp.PACKAGE, hp.FIRST_VERSION), "flow package")
    context.http_project.try_to_record()


@when("a run of the flow that reads the orders ends")
def step_orders_run_ends(context):
    context.http_project.run_to_end()


@when("a run of the flow that reads the orders ends, its code logging everything it was given")
def step_logging_run_ends(context):
    context.http_project.log_everything()
    _ok(context.http_project.run_well())


@when('a flow delivers that price through "{name:HText}"')
def step_flow_delivers_price(context, name):
    _is(name, hp.CONNECTION, "connection")
    sku, price = REFUSED_PRICE
    context.http_project.deliver({shop_api.SKU: sku, shop_api.PRICE: price})


# -- what the page shows ----------------------------------------------------------------------------------


@then("the page shows the read side as ready, signing in with an API key at the shop's address")
def step_page_shows_ready(context):
    _ok(context.sign_in_card.ready_problem(hp.READ, hp.API_KEY, context.http_project.shop.address()))


@then("the write side still shows that nothing is chosen")
def step_write_side_not_chosen(context):
    _ok(context.sign_in_card.nothing_chosen_problem(hp.WRITE))


@then("the form asks for the address, the user, the password and a reason")
def step_form_asks_for(context):
    seen = context.sign_in_card.fields_seen()
    wanted = {card.ADDRESS_LABEL, card.USER_LABEL, card.PASSWORD_LABEL, card.REASON_LABEL}
    assert set(seen) == wanted, "the form asks for %r, not %r" % (seen, wanted)


@then("it asks for no API key and no client id")
def step_form_asks_no_key(context):
    seen = context.sign_in_card.fields_seen()
    others = [label for label in seen if label in (card.KEY_LABEL, card.CLIENT_ID_LABEL)]
    assert seen and not others, "the form asks for %r" % seen


@then("the choice is refused, saying to give the API key")
def step_refused_give_key(context):
    _ok(context.sign_in_card.refused_problem(card.GIVE_THE_KEY))


@then("the choice is refused, saying a new address needs the API key again")
def step_refused_key_again(context):
    _ok(context.sign_in_card.refused_problem(card.KEY_AGAIN))


@then("the choice is refused, saying the address must start with https")
def step_refused_needs_https(context):
    _ok(context.sign_in_card.refused_problem(card.NEEDS_HTTPS))


@then("the page shows the read side as it was, with no sign-in")
def step_page_shows_as_it_was(context):
    context.sign_in_card.open(hp.CONNECTION)
    _ok(context.sign_in_card.ready_problem(hp.READ, hp.NO_SIGN_IN, context.http_project.shop.address()))


@then("the page still shows the shop's address")
def step_page_still_shows_address(context):
    context.sign_in_card.open(hp.CONNECTION)
    _ok(context.sign_in_card.ready_problem(hp.READ, hp.API_KEY, context.http_project.shop.address()))


# -- how a run signed in -------------------------------------------------------------------------------------


@then("a run of the flow that reads the orders signs in with the shop's key in \"{header:HText}\"")
def step_run_signs_in_in_header(context, header):
    _is(header, hp.DEFAULT_HEADER, "shop's header")
    _ok(_signed_in_with_key(context.http_project))


@then("a run of the flow that reads the orders signs in with that key")
def step_run_signs_in_with_key(context):
    _ok(_signed_in_with_key(context.http_project))


@then("the shop's API got the key with each call")
def step_shop_got_key(context):
    project = context.http_project
    _ok(project.workers.run_succeeded(project.runs_of_flow[-1]))
    calls = project.shop.calls()
    without = [call for call in calls if call.headers.get(hp.DEFAULT_HEADER.lower()) != hp.SHOP_KEY]
    assert calls and not without, "the shop got %d calls, these without its key: %r" % (len(calls), without)


@then("the settings the read was given hold no key")
def step_settings_hold_no_key(context):
    given_ = context.http_project.settings_given()
    assert given_, "the flow's code noted no read"
    holding = [sorted(held) for held in given_ if hp.SHOP_KEY in json.dumps(held)]
    assert not holding, "the settings a read was given hold the key, among: %r" % holding


@then("the next read of the orders fails before any call, saying to set the API key")
def step_next_read_fails(context):
    project = context.http_project
    project.run_failing()
    _ok(project.read_failed_saying(hp.NOT_SET % (hp.READ, hp.CONNECTION)))
    calls = project.shop.calls() + project.other_shop.calls()
    assert not calls, "a shop was called: %r" % calls


@then('the read fails, saying the API key of the read side of "{name:HText}" isn\'t set')
def step_read_fails_not_set(context, name):
    _ok(context.http_project.read_failed_saying(hp.NOT_SET % (hp.READ, name)))


@then("the shop's API was not called")
def step_shop_not_called(context):
    calls = context.http_project.shop.calls()
    assert not calls, "the shop was called: %r" % calls


@then('the read fails, saying the shop refused the API key of the read side of "{name:HText}"')
def step_read_fails_refused(context, name):
    _ok(context.http_project.read_failed_saying(hp.REFUSED % (name, hp.READ)))


@then("the read fails, saying a signed-in call may go only to the side's address")
def step_read_fails_elsewhere(context):
    project = context.http_project
    _ok(project.read_failed_saying(hp.ELSEWHERE % project.other_shop.address()))


@then("the other address was never sent the key")
def step_elsewhere_not_sent_key(context):
    calls = context.http_project.other_shop.calls()
    assert not calls, "the other address was called: %r" % calls


# -- where a key or a password may not show ------------------------------------------------------------------


@then('the connection "{name:HText}" shows the read side\'s API key as not set')
def step_key_not_set(context, name):
    _ok(context.connections.shows_side_secret(name, hp.READ, hp.KEY_SECRET, is_set=False))


@then('the connection "{name:HText}" holds no API key for the read side')
def step_holds_no_key(context, name):
    _is(name, hp.CONNECTION, "connection")
    shown = context.http_project.side_shows_key(hp.READ)
    assert shown in (None, cc.SECRET_NOT_SET), "the read side's API key is shown as %r" % shown


@then("the audit log shows the API key removed, with no value of it")
def step_audit_key_removed(context):
    _ok(context.http_project.key_removal_problem(hp.READ, hp.SHOP_KEY))


@then("no page, log line or audit record holds the password, plain or as the call sent it")
def step_password_nowhere(context):
    project = context.http_project
    assert hp.GIVEN_LINE in project.workers.output(), "the flow's code logged nothing of what it was given"
    sent_in = [call for call in project.shop.calls() if call.headers.get("authorization")]
    assert sent_in, "the shop got no call signed in with the password"
    page = _card(context)
    context.connections_list.open()
    page.open_form(hp.CONNECTION, hp.READ)
    page.open_path(run_path(project.runs_of_flow[-1]))
    sent = base64.b64encode(("%s:%s" % (hp.SHOP_USER, hp.SHOP_PASSWORD)).encode()).decode()
    places = [place for value in (hp.SHOP_PASSWORD, sent)
              for place in cpages.sources_holding(value, context.connections_list, page)
              + context.connections.places_holding(value) + context.connections.database_places_holding(value)]  # fmt: skip
    places += ["the worker's output" for value in (hp.SHOP_PASSWORD, sent) if value in project.workers.output()]
    assert not places, "the password is held in: %s" % "; ".join(places)


@then("the price is set aside with the message, the key masked in it")
def step_price_set_aside_masked(context):
    project = context.http_project
    _ok(project.set_aside_saying(REFUSED_PRICE[0], REPEATS_THE_KEY % cc.MASK))
    places = context.connections.places_holding(hp.SHOP_KEY) + context.connections.database_places_holding(hp.SHOP_KEY)
    assert not places, "the key is held in: %s" % "; ".join(places)


@then('recording "{package_version:HText}" is refused, saying the API key must be a secret')
def step_recording_refused(context, package_version):
    _is(package_version, "%s %s" % (hp.PACKAGE, hp.FIRST_VERSION), "flow package")
    _ok(context.http_project.recording_refused_saying(hp.KEY_NOT_SECRET))
