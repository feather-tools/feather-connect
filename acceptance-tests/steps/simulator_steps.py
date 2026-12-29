"""Steps of the simulator capability (openspec/changes/simulator-app): the
simulator app, shown with ERP 1's materials and prices and POS 1's items
(openspec/changes/light-simulator).

"The user" is a person on the control page (pages/simulator_control_page.py),
"a test" drives the control API (pages/simulator_control_api.py), "a
developer" downloads a system's description of its calls, and "a program"
calls ERP 1 at its own address (pages/erp_program.py), signing in first as
it can. The simulator itself is started for each scenario
(support/simulator.py); "the simulator is running with ERP 1" and "with
POS 1" are the ERP's and the POS's own steps (steps/erp_steps.py,
steps/pos_steps.py).
"""

import time
from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.erp_program import MATERIALS, NOT_FOUND, OK, PRICES, SERVER_ERROR, TOO_MANY_CALLS
from pages.simulator_control_api import share_of

SIGN_IN_PATH = "/oauth/token"
PRICES_PATH = "/api/prices"  # the read of the prices list, as ERP 1's description names it


@parse.with_pattern(r"\d+\.\d{2}")
def _price(text):
    return text


register_type(Price=_price)


def _start(context):
    """The scenario's simulator, started with ERP 1."""
    context.erp_api.start()


def _has_price(read, material, amount):
    """Whether a read of the prices got `material` at `amount` ("129.00")."""
    return Decimal(amount) in read.amounts_of(material)


def _materials(read):
    """The material numbers a read of the materials got, sorted."""
    return sorted(read.materials())


# -- the simulator, started ------------------------------------------------


@given("the settings name the production environment")
def step_production_settings(context):
    context.simulator.name_in_settings("FCON_ENVIRONMENT", "production")


@when("a developer starts the simulator")
def step_developer_starts(context):
    context.simulator_exit = context.simulator.run_until_it_exits()


@then("it does not start")
def step_does_not_start(context):
    ended = context.simulator_exit
    assert not ended.timed_out, "it started and kept running; it should have refused"
    assert ended.code not in (0, None), "it ended with exit code %r; a refusal ends with another" % ended.code


@then("it says that it never runs in production, only in development and test environments")
def step_says_never_in_production(context):
    said = context.simulator_exit.stderr
    lowered = " ".join(said.lower().split())
    for words in ("never runs in production", "development and test environments"):
        assert words in lowered, "expected it to say %r, it said:\n%s" % (words, said)
    assert "traceback" not in lowered, "a refusal shows no traceback, it said:\n%s" % said


@when("the simulator is stopped and started again")
def step_simulator_restarted(context):
    context.simulator.restart()


# -- the control page ------------------------------------------------------


@given("the user has the control page open at ERP 1's prices")
def step_user_has_page_open_at_prices(context):
    _start(context)
    context.simulator_page.open_at_prices()


@when("the user opens the control page")
def step_user_opens_page(context):
    context.simulator_page.open()


@then("it shows ERP 1 with its address, in manual mode")
def step_shows_system(context):
    shown, text = context.simulator_page.shows_system()
    assert shown, "expected ERP 1's card with its full address, it shows:\n%s" % text
    mode = context.simulator_page.mode()
    assert mode == "manual", "expected manual mode, the page shows %r" % mode


@then('it shows ERP 1\'s prices, among them "{material}" at {price:Price}')
def step_shows_price(context, material, price):
    context.simulator_page.open_at_prices()
    amounts = context.simulator_page.prices_of(material)
    assert amounts == [price], "expected %s at %s, the page shows it at %r" % (material, price, amounts)


@then("it shows ERP 1 with {count:d} failure scenario on")
@then("it shows ERP 1 with {count:d} failure scenarios on")
def step_shows_scenarios_on(context, count):
    shown = context.simulator_page.failure_scenarios_on()
    assert shown == count, "expected ERP 1's card to say %d failure scenarios on, it says %d" % (count, shown)


@given('the user has deleted the material "{material}"')
@when('the user deletes the material "{material}" on the control page')
def step_user_deletes(context, material):
    _start(context)
    context.simulator_page.delete_material(material)


@when('the user changes the price of "{material}" to {price:Price} on the control page')
def step_user_changes_price(context, material, price):
    context.simulator_page.change_price(material, price)


@then('within {seconds:d} seconds the open page shows "{material}" at {price:Price}, without being reloaded')
def step_open_page_shows(context, seconds, material, price):
    shown, amounts = context.simulator_page.shows_price_within(material, price, seconds)
    assert shown, "expected %s at %s within %d s, the page shows it at %r" % (material, price, seconds, amounts)
    assert context.simulator_page.was_not_reloaded(), "the page was reloaded; it should have updated itself"


@then('the control page shows the item "{name}" among what POS 1 was sent')
def step_page_shows_item_sent(context, name):
    names = [shown for _material, shown in context.pos_page.items_sent()]
    assert name in names, "expected the item %r among what POS 1 was sent, the page shows %r" % (name, names)


@then("the control page lists that read of the prices, answered as refused, with the time it took")
def step_page_lists_refused_read(context):
    found, calls = context.simulator_page.refused_reads_of_the_prices()
    assert found, "expected a refused read of the prices with its time, the page lists:\n%s" % "\n".join(
        map(repr, calls)
    )


# -- a test, through the control API ---------------------------------------


@when("a test puts ERP 1 in automatic mode, adding {adds:d} entries of each kind every second")
def step_test_puts_automatic(context, adds):
    context.noted_materials = _materials(context.erp_program.read_signing_in(MATERIALS))
    context.simulator_api.put_in_automatic_mode(adds=adds, interval_s=1)


@given("a test has put ERP 1 in automatic mode, adding {adds:d} entries of each kind every second")
def step_test_has_put_automatic(context, adds):
    _start(context)
    context.simulator_api.put_in_automatic_mode(adds=adds, interval_s=1)


@when("the test puts it back in manual mode")
def step_test_puts_manual(context):
    context.simulator_api.put_in_manual_mode()


@when('a test changes the price of "{material}" to {price:Price}')
@given('the test has then changed the price of "{material}" to {price:Price}')
def step_test_changes_price(context, material, price):
    context.simulator_api.change_price(material, price)


@when("a test switches on {scenario}, for {share} of ERP 1")
def step_test_switches_on(context, scenario, share):
    _start(context)
    context.simulator_api.switch_on(scenario, share)


@given("a test has switched on {scenario}, for {share} of ERP 1")
def step_test_has_switched_on(context, scenario, share):
    _start(context)
    context.simulator_api.switch_on(scenario, share)


@given("a test has switched on {scenario}, for {share} of ERP 1, and switched off its flaky calls")
def step_test_has_switched_on_and_flaky_off(context, scenario, share):
    _start(context)
    context.simulator_api.switch_on(scenario, share)
    context.simulator_api.switch_flaky_calls(on=False)


@when("the test switches it off")
def step_test_switches_off(context):
    context.simulator_api.switch_off_the_last()


@when("a test switches on every failure scenario of ERP 1, for {share}")
def step_test_switches_every_on(context, share):
    context.simulator_api.switch_on_every_scenario(share)


@then("every failure scenario of ERP 1 is on, for {share}")
def step_every_scenario_on(context, share):
    expected = (True, share_of(share))
    scenarios = context.simulator_api.scenarios()
    off = {name: setting for name, setting in scenarios.items() if setting != expected}
    assert scenarios and not off, "expected every failure scenario on for %s, these are not: %r" % (share, off)


@when("the test switches off ERP 1's flaky calls")
def step_test_switches_flaky_off(context):
    context.simulator_api.switch_flaky_calls(on=False)


@when("the test switches ERP 1's flaky calls back on")
def step_test_switches_flaky_on(context):
    context.simulator_api.switch_flaky_calls(on=True)


@then("{scenario} are still set on, for {share} of ERP 1")
def step_scenario_still_on(context, scenario, share):
    setting = context.simulator_api.setting_of(scenario)
    expected = (True, share_of(share))
    assert setting == expected, "expected %s still set on for %s, it is set %r" % (scenario, share, setting)


@then('a test reading what POS 1 was sent gets the item "{name}"')
def step_test_reads_item_sent(context, name):
    names = [sent for _material, sent in context.pos_api.items_sent()]
    assert name in names, "expected the item %r among what POS 1 was sent, the test read %r" % (name, names)


@given('a test has deleted the material "{material}" from ERP 1')
def step_test_has_deleted(context, material):
    _start(context)
    context.simulator_api.delete_material(material)


@when("a test resets ERP 1")
def step_test_resets(context):
    context.simulator_api.reset()


@given("a test has reset ERP 1, made {rounds:d} rounds of automatic changes, and noted the prices")
def step_test_has_reset_and_noted(context, rounds):
    _start(context)
    context.simulator_api.reset()
    context.simulator_api.make_rounds(rounds)
    read = context.erp_program.read_signing_in(PRICES)
    assert read.status == OK, "the prices could not be read to note them: %r" % read
    context.noted_prices = read.prices()


@when("the test resets it again and makes {rounds:d} rounds of automatic changes")
def step_test_resets_again(context, rounds):
    context.simulator_api.reset()
    context.simulator_api.make_rounds(rounds)


# -- a developer, downloading a description ----------------------------------


@when("a developer downloads ERP 1's description of its calls")
def step_developer_downloads_description(context):
    context.description = context.simulator_api.description()


@then("it describes the call that signs in and the call that reads the prices, among others")
def step_describes_sign_in_and_prices(context):
    paths = context.description.get("paths", {})
    operations = [(method.upper(), path) for path, item in paths.items() for method in item]
    signs_in = [path for method, path in operations if method == "POST" and path.endswith(SIGN_IN_PATH)]
    reads_prices = [path for method, path in operations if method == "GET" and path.endswith(PRICES_PATH)]
    assert signs_in, "expected a call that signs in (POST ...%s), it describes %r" % (SIGN_IN_PATH, operations)
    assert reads_prices, "expected a read of the prices (GET ...%s), it describes %r" % (PRICES_PATH, operations)
    assert len(operations) > 2, "expected other calls besides, it describes only %r" % operations


# -- a program, at ERP 1's address -------------------------------------------


@when("a program reads the prices at ERP 1's address")
def step_program_reads_prices(context):
    context.erp_program.read_signing_in(PRICES)


@then('it gets the prices the page shows, among them "{material}" at {price:Price}')
def step_gets_prices_the_page_shows(context, material, price):
    read = context.erp_program.last
    assert _has_price(read, material, price), "expected %s at %s, the program got %r" % (material, price, read)
    shown = [(material, Decimal(amount)) for material, amount in context.simulator_page.prices()]
    assert read.prices() == shown, "the program got %r, the page shows %r" % (read.prices(), shown)


@then('a program reading the prices gets "{material}" at {price:Price}')
@then('a program reading the prices at ERP 1\'s address gets "{material}" at {price:Price}')
def step_program_gets_price(context, material, price):
    read = context.erp_program.read_signing_in(PRICES)
    assert _has_price(read, material, price), "expected %s at %s, the program got %r" % (material, price, read)


@then('a program reading the materials at ERP 1\'s address no longer gets "{material}"')
@then('a program reading the materials does not get "{material}"')
def step_program_does_not_get_material(context, material):
    read = context.erp_program.read_signing_in(MATERIALS)
    assert read.status == OK, "the materials could not be read: %r" % read
    assert material not in _materials(read), "expected no %s, the program got %r" % (material, _materials(read))


@then('a program reading the materials gets "{material}"')
def step_program_gets_material(context, material):
    read = context.erp_program.read_signing_in(MATERIALS)
    assert material in _materials(read), "expected %s, the program got %r" % (material, read)


@when("a program reads the {name}'s price alone")
def step_program_reads_price_alone(context, name):
    context.erp_program.try_to_sign_in()
    context.erp_program.read_one(PRICES, context.erp_api.material_named(name))


@then("it is told the price is not there")
def step_told_price_not_there(context):
    answer = context.erp_program.last
    assert answer.status == NOT_FOUND and answer.error(), (
        "expected to be told the price is not there (404, with what is wrong), the program got %r" % answer
    )


@then('a program reading the prices does not get the price of "{material}"')
def step_program_does_not_get_price(context, material):
    read = context.erp_program.read_signing_in(PRICES)
    assert read.status == OK, "the prices could not be read: %r" % read
    count = len(read.amounts_of(material))
    assert count == 0, "expected no price of %s, the program got it %d times: %r" % (material, count, read)


@then('a program reading the prices gets the price of "{material}" twice')
def step_program_gets_price_twice(context, material):
    read = context.erp_program.read_signing_in(PRICES)
    count = len(read.amounts_of(material))
    assert count == 2, "expected %s's price twice, the program got it %d times: %r" % (material, count, read)


@then("a program reading the prices is told it made too many calls, and when it may try again")
def step_program_told_too_many(context):
    read = context.erp_program.read_signing_in(PRICES)
    assert read.status == TOO_MANY_CALLS, "expected to be told too many calls (429), the program got %r" % read
    retry_after = read.last.header("Retry-After")
    assert retry_after and retry_after.strip().isdigit(), (
        "expected when it may try again (Retry-After in seconds), got %r" % retry_after
    )


@then("a program reading the prices is told the call failed")
def step_program_told_failed(context):
    read = context.erp_program.read_signing_in(PRICES)
    assert read.status == SERVER_ERROR, "expected to be told the call failed (500), the program got %r" % read


@then(
    "after {seconds:d} seconds a program reading the materials gets at least {more:d} more materials than at the "
    'start, "{material}" among them'
)
def step_program_gets_more_after(context, seconds, more, material):
    at_start = len(context.noted_materials)
    time.sleep(seconds)  # the spec's own wait: what automatic mode adds in that time
    read = context.erp_program.read_signing_in(MATERIALS)
    got = _materials(read)
    assert read.status == OK, "the materials could not be read: %r" % read
    assert len(got) >= at_start + more, "expected at least %d materials (%d at the start), the program got %d" % (
        at_start + more,
        at_start,
        len(got),
    )
    assert material in got, "expected %s among the materials, the program got %r" % (material, got)


@then("a program reading the materials twice, {seconds:d} seconds apart, gets the same materials both times")
def step_program_reads_twice_apart(context, seconds):
    first = _materials(context.erp_program.read_signing_in(MATERIALS))
    status = context.erp_program.last.status
    time.sleep(seconds)  # the spec's own wait: long enough for automatic mode to have changed something
    read = context.erp_program.read_signing_in(MATERIALS)
    assert status == OK and read.status == OK, "the materials could not be read: %r" % read
    assert first == _materials(read), "the materials changed between the reads: %r, then %r" % (first, _materials(read))


@then('of {reads:d} reads of the prices by a program, some fail and some get "{material}" at {price:Price}')
def step_some_reads_fail(context, reads, material, price):
    results = [context.erp_program.read_signing_in(PRICES) for _ in range(reads)]
    failed = [read for read in results if read.status != OK]
    got = [read for read in results if read.status == OK and _has_price(read, material, price)]
    assert failed, "expected some of the %d reads to fail, none did" % reads
    assert got, "expected some of the %d reads to get %s at %s, none did: %r" % (reads, material, price, failed[:3])
    assert len(failed) + len(got) == reads, "every read should either fail or get %s at %s: %r" % (
        material,
        price,
        [read for read in results if read.status == OK and not _has_price(read, material, price)][:3],
    )


@then("a program reading the prices gets the same prices as noted")
def step_program_gets_noted(context):
    read = context.erp_program.read_signing_in(PRICES)
    assert read.prices() == context.noted_prices, "expected the prices noted %r, the program got %r" % (
        context.noted_prices,
        read.prices(),
    )
