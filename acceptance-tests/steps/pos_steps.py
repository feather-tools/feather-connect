"""Steps of the pos-simulator capability (openspec/changes/light-simulator): the light POS 1, a
plug-in of the simulator app, with its bills and their lines and the items and prices it is sent.

"A program" calls POS 1 at its own address, as a connector would (pages/pos_program.py); "a
test" drives the control API (pages/pos_control_api.py); "the user" is a person on the control
page, at POS 1's card (pages/pos_control_page.py). The simulator is started for each scenario
(support/simulator.py) with POS 1 alone.

'a test has switched on ..., for every call of POS 1' is also a step of the oauth2-sign-in
scenarios, which sign in to POS 1.
"""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.pos_program import BILL, INVALID_GRANT, OK, TOTAL, UNAUTHORIZED, as_decimal, lines_of

BILL_LINE = r'\d+ "[^"]+" at \d+\.\d{2} rupees'  # one line of a bill in words: 2 "TEA-001" at 120.00 rupees


@parse.with_pattern(r"\d+\.\d{2}")
def _money(text):
    """An amount in rupees, as the words give it: "135.00"."""
    return Decimal(text)


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"%s(?: and %s)*" % (BILL_LINE, BILL_LINE))
def _bill_lines(text):
    """The lines of a bill the words name, each as (quantity, material, price "120.00")."""
    found = parse.findall('{quantity:d} "{material}" at {price} rupees', text)
    return [(one["quantity"], one["material"], one["price"]) for one in found]


register_type(Money=_money, PosText=_text, BillLines=_bill_lines)


def _start(context):
    """Starts the scenario's simulator with POS 1 alone, unless it already runs."""
    context.pos_api.start()


def _program(context):
    return context.pos_program


def _program_with_token(context):
    """The simulator started and the program holding an access token."""
    _start(context)
    _program(context).has_access_token()
    return _program(context)


def _read_bills_problem(read, count):
    """Why a read did not get `count` bills, if it did not."""
    if not read.answered():
        return "the bills could not be read: %r" % read
    return None if len(read.bills()) == count else "expected %d bills, the program got %r" % (count, read.numbers())


def _told_to_sign_in(answer):
    """Fails the step unless `answer` tells the program to sign in (401, with what is wrong)."""
    assert answer.status == UNAUTHORIZED and answer.error, "expected to be told to sign in (401), got %r" % answer


# -- the simulator, and the access token ----------------------------------------------------------


@given("the simulator is running with POS 1")
def step_simulator_running_with_pos_1(context):
    _start(context)


@given("a program has an access token for POS 1")
def step_program_has_token(context):
    _program_with_token(context)


@given("a program has an access token for POS 1 and has noted the time")
def step_program_has_token_noted_time(context):
    _program_with_token(context).note_time()


@when("a program trades its refresh token for an access token and reads the bills of POS 1")
def step_trades_and_reads(context):
    _program_with_token(context).read_bills()


@when("a program reads the bills of POS 1 without an access token")
def step_reads_without_token(context):
    _start(context)
    _program(context).read_bills()


@when("the program trades its refresh token again")
def step_trades_again(context):
    _program(context).get_access_token()


@then("it was told its access token lasts {seconds:d} seconds")
def step_told_lifetime(context, seconds):
    lifetime = _program(context).token_lifetime()
    assert lifetime == seconds, "expected an access token lasting %d seconds, the answer said %r: %r" % (
        seconds, lifetime, _program(context).token_answer)  # fmt: skip


@then("it is told the refresh token is not accepted, and gets no access token")
def step_told_refresh_token_not_accepted(context):
    error, got_token = _program(context).token_refusal()
    answer = _program(context).token_answer
    assert error == INVALID_GRANT and not got_token, "expected invalid_grant and no access token, got %r" % answer


@then("it is told it must sign in, and gets no bill")
def step_told_to_sign_in_no_bill(context):
    read = _program(context).read
    _told_to_sign_in(read.last)
    assert not read.bills(), "the program got bills without an access token: %r" % read


@then("it is told it must sign in again")
def step_told_to_sign_in_again(context):
    _told_to_sign_in(_program(context).read.last)


@then("after trading its refresh token again it gets the {count:d} bills")
def step_trades_again_gets_bills(context, count):
    program = _program(context)
    program.forget_access_token()
    program.has_access_token()
    problem = _read_bills_problem(program.read_bills(), count)
    assert problem is None, problem


@then("it still gets the {count:d} bills with the access token it had")
def step_still_gets_bills(context, count):
    problem = _read_bills_problem(_program(context).read_bills(), count)
    assert problem is None, problem


# -- a test, through the control API ------------------------------------------------------------


@given("a test has made every access token of POS 1 expire now")
def step_tokens_expire_now(context):
    context.pos_api.expire_access_tokens_now()


@given("a test has switched on {scenario}, for {share} of POS 1")
def step_test_has_switched_on(context, scenario, share):
    _start(context)
    context.pos_api.switch_on(scenario, share)


# -- the bills ----------------------------------------------------------------------------------


@when("the program reads the bills with its access token")
def step_reads_bills(context):
    _program(context).read_bills()


@when('the program reads the bill "{number:PosText}" alone')
def step_reads_bill_alone(context, number):
    _program(context).read_bill(number)


@when("the program reads the bills {per_page:d} to a page")
def step_reads_bill_pages(context, per_page):
    _program(context).read_bills(per_page=per_page)


@when("the program reads the bills changed since the noted time")
def step_reads_bills_changed_since(context):
    _program(context).read_bills_changed_since_noted()


@then('it gets {count:d} bills, among them "{number:PosText}" for {total:Money} rupees')
def step_gets_bills(context, count, number, total):
    read = _program(context).read
    problem = _read_bills_problem(read, count)
    assert problem is None, problem
    assert read.totals_of(number) == [total], "expected %s for %s, the program got %r" % (number, total, read)


@then('it gets "{number:PosText}" for {total:Money} rupees, with {lines:BillLines}')
def step_gets_bill_with_lines(context, number, total, lines):
    answer = _program(context).last
    bill = answer.json
    assert answer.status == OK and bill.get(BILL) == number, "expected the bill %s, got %r" % (number, answer)
    expected = [(quantity, material, Decimal(price)) for quantity, material, price in lines]
    assert as_decimal(bill.get(TOTAL)) == total, "expected %s for %s, got %r" % (number, total, answer)
    assert lines_of(bill) == expected, "expected the lines %r, got %r" % (expected, lines_of(bill))


@then("it gets {pages:d} pages of {sizes} bills, the last saying no more follow")
def step_gets_pages_of_bills(context, pages, sizes):
    read = _program(context).read
    expected = [int(size) for size in sizes.replace(" and ", ", ").split(", ")]
    assert read.answered(), "the bills could not be read: %r" % read
    assert len(expected) == pages and read.page_sizes() == expected, "expected pages of %s, the program got %r" % (
        expected, read.page_sizes())  # fmt: skip
    assert not read.more_follow(), "the last page said more follow: %r" % read.last


@then('it gets "{number:PosText}" alone, for {total:Money} rupees, with its one line')
def step_gets_bill_alone(context, number, total):
    read = _program(context).read
    assert read.answered() and read.numbers() == [number], "expected only %s, the program got %r" % (number, read)
    bill = read.bills()[0]
    assert read.totals_of(number) == [total], "expected %s for %s, the program got %r" % (number, total, read)
    assert len(lines_of(bill)) == 1, "expected %s with one line, the program got %r" % (number, bill)


@given('the user has then added the bill "{number:PosText}" and its line, {lines:BillLines}, on the control page')
def step_user_added_bill(context, number, lines):
    context.pos_page.add_bill(number, lines)


# -- items and prices sent ------------------------------------------------------------------------


@given('a program has an access token for POS 1 and has sent the item "{material:PosText}" "{name:PosText}" at '
       "{amount:Money} rupees")  # fmt: skip
def step_program_has_sent_item(context, material, name, amount):
    program = _program_with_token(context)
    program.sent(program.send_item(material, name), "the item %s" % material)
    program.sent(program.send_price(material, "%.2f" % amount), "the price of %s" % material)


@when('the program sends the price of "{material:PosText}" as {amount:Money} rupees')
def step_program_sends_price(context, material, amount):
    program = _program(context)
    program.sent(program.send_price(material, "%.2f" % amount), "the price of %s" % material)


@when('a program creates the item "{name:PosText}" with the SKU "{material:PosText}" at {amount:Money}')
def step_program_creates_item(context, name, material, amount):
    program = _program_with_token(context)
    program.sent(program.send_item(material, name), "the item %s" % material)
    program.sent(program.send_price(material, "%.2f" % amount), "the price of %s" % material)


@then('POS 1 was sent the item "{name:PosText}" and one price for "{material:PosText}", {amount:Money} rupees')
def step_pos_was_sent(context, name, material, amount):
    items = context.pos_api.items_sent()
    prices = context.pos_api.prices_sent_for(material)
    assert (material, name) in items, "expected the item %s %r among what POS 1 was sent: %r" % (material, name, items)
    assert prices == [amount], "expected one price for %s, %s; POS 1 was sent %r" % (material, amount, prices)

