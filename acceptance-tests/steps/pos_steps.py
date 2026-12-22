"""Steps of the pos-simulator capability (openspec/changes/pos-simulator):
POS 1, a plug-in of the simulator app.

"A program" calls POS 1 at its own address as a connector would
(pages/pos_program.py), "a test" drives it through the simulator's control
API (pages/pos_control_api.py), and "the control page" is a person's
browser on its section (pages/pos_control_page.py). The simulator is
started for each scenario with POS 1 alone (support/simulator.py).
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import parse
from behave import given, register_type, then, when
from pages.pos_program import as_decimal

SYSTEMS_SETTING = "FCON_SIMULATOR_SYSTEMS"
POS_1 = "pos-1"
NOT_AUTHORIZED = (401, 57)  # the POS's status and code for a token it does not take
NO_SUCH_ORGANIZATION = (400, 6041)
INVALID_VALUE = (400, 1001)
NO_SUCH_INVOICE = (404, 1002)
DAILY_LIMIT = (429, 45)
REFRESH_TOKEN_INVALID = (400, "invalid_code")
FAILED_CALL = 500
MIDNIGHT_SLACK_S = 5  # how far "after midnight UTC" may be from midnight, for the call's own time


@parse.with_pattern(r"-?\d+\.\d{2}")
def _money(text):
    return Decimal(text)


register_type(Money=_money)


def _start(context):
    """Starts the scenario's simulator with POS 1 alone, unless it already runs."""
    context.simulator.name_in_settings(SYSTEMS_SETTING, POS_1)
    context.simulator.start()


def _program_with_token(context):
    """The simulator started and the program holding an access token."""
    _start(context)
    context.pos_program.has_access_token()
    return context.pos_program


def _told(answer, status, code):
    """Fails the step unless `answer` has `status` and the POS's `code`."""
    assert answer.status == status and answer.code == code, "expected %d with code %r, the program got %r" % (
        status,
        code,
        answer,
    )


# -- the simulator and the access token --------------------------------------


@given("the simulator is running with POS 1")
def step_simulator_running_with_pos_1(context):
    _start(context)


@given("a program has got an access token with the POS's refresh token")
@given("a program has an access token for POS 1")
def step_program_has_token(context):
    _program_with_token(context)


@when("a program gets an access token with the POS's refresh token")
@given("the program has then got a new access token with its refresh token")
def step_program_gets_token(context):
    context.pos_program.get_access_token()


@then("it is told the access token lasts {seconds:d} seconds")
def step_told_token_lasts(context, seconds):
    answer = context.pos_program.token_answer
    lifetime = context.pos_program.token_lifetime()
    assert answer.status == 200 and lifetime == seconds, "expected an access token lasting %d s, got %r" % (
        seconds,
        answer,
    )


@then("it is told the refresh token is invalid, and gets no access token")
def step_told_refresh_token_invalid(context):
    answer = context.pos_program.token_answer
    error, has_token = context.pos_program.token_refusal()
    status, expected = REFRESH_TOKEN_INVALID
    assert answer.status == status and error == expected, "expected %d with the error %r, got %r" % (
        status,
        expected,
        answer,
    )
    assert not has_token, "a refused refresh token gives no access token, got %r" % answer


@given("a test has then made the POS's access tokens expire now")
def step_test_expires_tokens(context):
    context.pos_api.expire_access_tokens_now()


@given("a test has made a program's access token for POS 1 expire now")
def step_test_has_expired_programs_token(context):
    _program_with_token(context)
    context.pos_api.expire_access_tokens_now()


@when("a test gives every failure scenario of POS 1 {share}, in one step, leaving each on or off as it was")
def step_test_gives_every_scenario_share(context, share):
    context.pos_api.give_every_scenario_share(share)


@then("the program reading the invoices with its new access token gets the {count:d} invoices")
def step_program_with_new_token_gets_invoices(context, count):
    read = context.pos_program.read_invoices()
    assert read.answered, "the invoices could not be read with the new access token: %r" % read
    assert len(read.invoices()) == count, "expected %d invoices, the program got %r" % (count, read.numbers())


@then("it is told it is not authorized, and gets no invoices")
def step_told_not_authorized(context):
    read = context.pos_program.read
    _told(read.last, *NOT_AUTHORIZED)
    assert not read.invoices(), "a refused read gets no invoices, the program got %r" % read


# -- failure scenarios, switched on by a test --------------------------------


@given("a test has switched on {scenario}, for {share} of POS 1")
def step_test_has_switched_on(context, scenario, share):
    _start(context)
    context.pos_api.switch_on(scenario, share)


@given("a test has then switched on {scenario}, for {share} of POS 1")
def step_test_has_then_switched_on(context, scenario, share):
    context.pos_api.switch_on(scenario, share)


@then("it is told it made too many calls today, and to try again after midnight UTC")
def step_told_daily_limit(context):
    answer = context.pos_program.read.last
    _told(answer, *DAILY_LIMIT)
    assert "daily" in answer.message.lower(), "expected the POS's message about the daily limit, got %r" % answer
    retry_after = (answer.retry_after or "").strip()
    assert retry_after.isdigit(), "expected when to try again (Retry-After in seconds), got %r" % answer.retry_after
    try_again_at = datetime.now(UTC) + timedelta(seconds=int(retry_after))
    nearest_midnight = (try_again_at + timedelta(hours=12)).replace(hour=0, minute=0, second=0, microsecond=0)
    off_by = abs((try_again_at - nearest_midnight).total_seconds())
    assert off_by <= MIDNIGHT_SLACK_S, "expected to try again at midnight UTC, Retry-After %s s says %s" % (
        retry_after,
        try_again_at.isoformat(timespec="seconds"),
    )


@then("it is told the call failed, in the POS's words: a code and a message")
def step_told_failed_in_pos_words(context):
    answer = context.pos_program.read.last
    code = answer.code
    assert answer.status == FAILED_CALL, "expected a failed call (%d), the program got %r" % (FAILED_CALL, answer)
    assert isinstance(code, int) and not isinstance(code, bool) and code != 0, (
        "expected the POS's code (a number other than 0), got %r" % answer
    )
    assert answer.message.strip(), "expected the POS's message, got %r" % answer
    assert "detail" not in answer.json, "expected the POS's format, not the simulator's own, got %r" % answer


# -- the invoices --------------------------------------------------------------


@when("the program reads the invoices with its access token")
def step_program_reads_invoices(context):
    context.pos_program.read_invoices()


@then('it gets the {count:d} invoices, among them "{number}" for {total:Money}')
def step_gets_invoices(context, count, number, total):
    read = context.pos_program.read
    assert read.answered, "the invoices could not be read: %r" % read
    assert len(read.invoices()) == count, "expected %d invoices, the program got %r" % (count, read.numbers())
    assert read.totals_of(number) == [total], "expected %r for %s, the program got %r" % (
        number,
        total,
        read.totals_of(number),
    )


@when("the program reads the invoices of the organization {organization:d}")
def step_program_reads_other_organization(context, organization):
    context.pos_program.read_invoices(organization=str(organization))


@then("it is told the organization does not exist")
def step_told_no_such_organization(context):
    read = context.pos_program.read
    _told(read.last, *NO_SUCH_ORGANIZATION)
    assert not read.invoices(), "a refused read gets no invoices, the program got %r" % read


@given("a program has an access token for POS 1 and has noted the time")
def step_program_has_token_and_noted_time(context):
    _program_with_token(context).note_time()


@given('a test has then changed the total of "{number}" to {total:Money}')
def step_test_changes_total(context, number, total):
    context.pos_api.change_total(number, str(total))


@when("the program reads the invoices changed since the noted time")
def step_program_reads_changed_since(context):
    context.pos_program.read_invoices_changed_since_noted()


@then('it gets "{number}" for {total:Money} alone')
def step_gets_invoice_alone(context, number, total):
    read = context.pos_program.read
    assert read.answered, "the invoices could not be read: %r" % read
    assert read.numbers() == [number], "expected %r alone, the program got %r" % (number, read.numbers())
    assert read.totals_of(number) == [total], "expected %r for %s, the program got %r" % (
        number,
        total,
        read.totals_of(number),
    )


@when("the program reads the invoices {per_page:d} to a page")
def step_program_reads_by_page(context, per_page):
    context.pos_program.read_invoices(per_page=per_page)


@then("it gets {pages:d} pages of {sizes} invoices, the last saying no more follow")
def step_gets_pages(context, pages, sizes):
    read = context.pos_program.read
    expected = [int(size) for size in sizes.replace(" and ", ", ").split(", ")]
    assert read.answered, "the pages could not be read: %r" % read
    assert len(read.pages) == pages and read.page_sizes() == expected, "expected %d pages of %r, got %r" % (
        pages,
        expected,
        read.page_sizes(),
    )
    assert not read.more_follow(), "the last page should say no more follow: %r" % read.last


@then("it gets each of the {count:d} invoices once")
def step_gets_each_once(context, count):
    numbers = context.pos_program.read.numbers()
    assert len(numbers) == count and len(set(numbers)) == count, "expected %d invoices once each, got %r" % (
        count,
        numbers,
    )


# -- the items and prices POS 1 was sent ---------------------------------------


@given('a program has created the item "{name}" with the SKU "{sku}" at {rate:Money} in POS 1')
def step_program_has_created_item(context, name, sku, rate):
    answer = _program_with_token(context).create_item(name, sku, str(rate))
    assert answer.status == 201, "the item %r was not created: %r" % (name, answer)


@when('the program creates the item "{name}" with the SKU "{sku}" at {rate:Money}')
@when('a program creates the item "{name}" with the SKU "{sku}" at {rate:Money}')
def step_program_creates_item(context, name, sku, rate):
    _start(context)
    context.pos_program.create_item(name, sku, str(rate))


@when('the program changes the price of "{sku}" to {rate:Money}')
def step_program_changes_price(context, sku, rate):
    context.pos_program.change_price(sku, str(rate))


@then('a test reading what POS 1 was sent gets the price {rate:Money} for "{sku}", beside the item "{name}"')
def step_test_reads_price_sent(context, rate, sku, name):
    prices = context.pos_api.prices_sent_for(sku)
    assert rate in prices, "expected the price %s for %r among what POS 1 was sent, got %r" % (rate, sku, prices)
    items = context.pos_api.items_sent()
    assert (name, sku) in items, "expected the item %r (%s) among what POS 1 was sent, got %r" % (name, sku, items)


@then(
    'the control page shows the item "{name}" and the price {rate:Money} for "{sku}" among what POS 1 was sent'
)
def step_page_shows_sent(context, name, rate, sku):
    items = context.pos_page.items_sent()
    assert (name, sku) in items, "expected the item %r (%s) on the page, it shows %r" % (name, sku, items)
    prices = context.pos_page.prices_sent_for(sku)
    assert rate in prices, "expected the price %s for %r on the page, it shows %r" % (rate, sku, prices)


@then('"{name}" is refused, the program told its price is invalid')
def step_item_refused_price_invalid(context, name):
    answer = context.pos_program.last
    _told(answer, *INVALID_VALUE)
    said = answer.message.lower()
    assert "rate" in said and "invalid" in said, "expected to be told the rate of %r is invalid, got %r" % (
        name,
        answer,
    )


@then('"{name}" is refused, the program told one of its values is invalid')
def step_item_refused_value_invalid(context, name):
    answer = context.pos_program.last
    _told(answer, *INVALID_VALUE)
    assert "invalid" in answer.message.lower(), "expected to be told a value of %r is invalid, got %r" % (
        name,
        answer,
    )


@then('POS 1 was sent "{kept}", and not "{refused}"')
def step_pos_1_was_sent_one_not_other(context, kept, refused):
    names = [name for name, _sku in context.pos_api.items_sent()]
    assert kept in names, "expected %r among the items POS 1 was sent, got %r" % (kept, names)
    assert refused not in names, "expected no %r among the items POS 1 was sent, got %r" % (refused, names)


@then("POS 1 was sent no item")
def step_pos_1_was_sent_no_item(context):
    items = context.pos_api.items_sent()
    assert not items, "expected no item among what POS 1 was sent, got %r" % items


# -- one invoice with its line items (design decision 8) ---------------------------------


def _line_items(answer):
    """The line items of the one invoice an answer holds, or []."""
    invoice = answer.json.get("invoice")
    lines = invoice.get("line_items") if isinstance(invoice, dict) else None
    return lines if isinstance(lines, list) else []


def _sells(line, quantity, name, sku, rate):
    """Whether a line item sells `quantity` of the item `name` with `sku` at `rate`."""
    return (
        line.get("quantity") == quantity
        and line.get("name") == name
        and line.get("sku") == sku
        and as_decimal(line.get("rate")) == rate
    )


@when('the program reads the invoice "{number}" alone')
def step_program_reads_invoice_by_number(context, number):
    program = context.pos_program
    program.read_invoice(program.invoice_id_of(number))


@when("the program reads the invoice {invoice_id:d} alone")
def step_program_reads_invoice_by_id(context, invoice_id):
    context.pos_program.read_invoice(str(invoice_id))


@then('it gets "{number}" with {count:d} line items')
def step_gets_invoice_with_lines(context, number, count):
    answer = context.pos_program.last
    invoice = answer.json.get("invoice") if answer.status == 200 and answer.code == 0 else None
    assert isinstance(invoice, dict) and invoice.get("invoice_number") == number, (
        "expected the invoice %r, the program got %r" % (number, answer)
    )
    lines = _line_items(answer)
    assert len(lines) == count, "expected %d line items, the program got %r" % (count, lines)


@then('a line item sells {quantity:d} "{name}", SKU "{sku}", at {rate:Money}, {total:Money} in all')
def step_line_item_sells(context, quantity, name, sku, rate, total):
    lines = _line_items(context.pos_program.last)
    found = [line for line in lines if _sells(line, quantity, name, sku, rate)]
    assert found and as_decimal(found[0].get("item_total")) == total, (
        "expected a line item selling %d %r (%s) at %s, %s in all; the program got %r"
        % (quantity, name, sku, rate, total, lines)
    )
    assert found[0].get("item_id"), "expected the line item to name its item_id, the program got %r" % found


@then("it is told the invoice does not exist")
def step_told_no_such_invoice(context):
    answer = context.pos_program.last
    _told(answer, *NO_SUCH_INVOICE)
    assert "invoice" not in answer.json, "a refused read gets no invoice, the program got %r" % answer


@when("a test makes a round of automatic changes adding {count:d} invoice")
def step_test_makes_round_adding_invoices(context, count):
    context.pos_invoices_before = context.pos_api.invoice_ids()
    context.pos_api.make_round_adding(count)


@then(
    'a program reading the new invoice alone gets one line item, selling "{name}", SKU "{sku}", at {rate:Money}'
)
def step_new_invoice_sells(context, name, sku, rate):
    new = context.pos_api.invoice_ids() - context.pos_invoices_before
    assert len(new) == 1, "expected one new invoice, POS 1 added %r" % sorted(new)
    answer = context.pos_program.read_invoice(str(new.pop()))
    lines = _line_items(answer)
    assert len(lines) == 1 and any(_sells(line, line.get("quantity"), name, sku, rate) for line in lines), (
        "expected one line item selling %r (%s) at %s, the program got %r" % (name, sku, rate, answer)
    )
    quantity = lines[0].get("quantity")
    assert isinstance(quantity, int) and quantity >= 1, "expected a quantity of 1 or more, got %r" % lines
