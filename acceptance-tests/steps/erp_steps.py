"""Steps of the ERP 1 simulator capability
(openspec/changes/erp-simulator): the simulated ERP 1 reached
through its integration layer, a plug-in of the simulator app.

"A program" calls ERP 1 at its own address, as the hub's ERP
connector would (pages/erp_program.py); "a test" drives the control API
(pages/erp_control_api.py); "the receiver" stands in for the hub
(support/hub_receiver.py); "the user" is a person on the control page
(pages/erp_control_page.py), in the one scenario that needs a browser.
The simulator is started for each scenario (support/simulator.py) with
ERP 1 alone.

The SAP S4 CPI connector's change (openspec/changes/connector-sap-s4-cpi) adds a product read with
its details, each price's sales area, a read after a key, an iFlow describing itself, who gave an
answer, and the push as a signed event the hub's webhook receiver takes.

Its postings (openspec/changes/sap-s4-cpi-writes) add documents found by their reference through
the write iFlow, a sales order item's prices, the token's session, a posting's lost answer and a
token expiring once.
"""

import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import parse
from behave import given, register_type, then, when
from pages import erp_control_api as api
from pages import erp_program as program
from pages.erp_control_api import MATERIAL_DOCUMENT_ITEMS, MATERIAL_DOCUMENTS, SALES_ORDER_ITEMS, SALES_ORDERS
from pages.erp_program import (
    AMOUNT,
    BAD_REQUEST,
    CREATED,
    CSRF_HEADER,
    CSRF_REFUSED_MESSAGE,
    CSRF_REQUIRED,
    CURRENCY,
    DESCRIPTION,
    RUPEES,
    FORBIDDEN,
    DOCUMENT_ITEM,
    DOCUMENT_ITEMS,
    DOCUMENT_YEAR,
    MATERIAL,
    MATERIAL_DOCUMENT,
    MOVED_QUANTITY,
    MOVED_UNIT,
    MOVEMENT_TYPE,
    NO_END,
    OK,
    ORDER_ITEM,
    ORDER_ITEMS,
    ORDERED_AS,
    ORDERED_QUANTITY,
    ORDERED_UNIT,
    PLAIN_TEXT,
    PLANT,
    PRECONDITION_FAILED,
    PRODUCT,
    RECORD,
    SALES_ORDER,
    SERVER_ERROR,
    UNAUTHORIZED,
    VALID_FROM,
    VALID_TO,
    ErpProgram,
    amount_of,
    odata_date,
)

PRICE_CHANGED = "price.changed"
ERP_SOURCE = "erp-1"  # how ERP 1 marks what it pushes (X-Fcon-Source)
EVENT_RECORDED_WITHIN_S = 5  # the push is recorded once the hub's answer is back
MONTHS = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6, "July": 7,
    "August": 8, "September": 9, "October": 10, "November": 11, "December": 12,
}  # fmt: skip


@parse.with_pattern(r"FG-\d+")
def _product(text):
    return text


@parse.with_pattern(r"\d+\.\d{2}")
def _amount(text):
    return text


LINE = r"\d+ [A-Z]{1,3} of FG-\d+"  # what one item of a posting asks for: "2 PC of FG-1001"


@parse.with_pattern(r"%s(?: and %s)*" % (LINE, LINE))
def _lines(text):
    """The (quantity, unit, product) of each item "2 PC of FG-1001 and 1 PC of FG-1002" names."""
    lines = []
    for line in text.split(" and "):
        quantity, unit, _of, product = line.split(" ")
        lines.append((int(quantity), unit, product))
    return lines


@parse.with_pattern(r"FG\S+")
def _any_product(text):
    """A product number with any characters in it after "FG" ("FG#100"), as a test may add one."""
    return text


@parse.with_pattern(r"\d{4}/\d{2}")
def _sales_area(text):
    """A sales area: a sales organisation and a distribution channel, "1000/10"."""
    return text


@parse.with_pattern(r"\d+")
def _digits(text):
    """A code of digits, kept as text: a barcode, a tax classification, a sales status ("02")."""
    return text


@parse.with_pattern(r"\d+\.\d+\.\d+")
def _version(text):
    """An iFlow's version: "1.0.0"."""
    return text


register_type(Product=_product, AnyProduct=_any_product, Amount=_amount, Lines=_lines, SalesArea=_sales_area,
              Digits=_digits, IflowVersion=_version)  # fmt: skip
DEFAULT_ORDERED_AS = "INV-000001"  # what a sales order is ordered as when the scenario names nothing


def _start(context, hub=False):
    """The scenario's simulator, started with ERP 1 (and, with `hub`, set to push to the receiver)."""
    context.erp_api.start(context.hub_receiver.address() if hub else None)


def _program_signed_in(context):
    """A program of its own, signed in, for a read the steps make after the scenario's own program."""
    reader = ErpProgram(context.simulator)
    reader.sign_in()
    return reader


def _today_utc():
    """Today's date on the simulator's clock (UTC; same machine)."""
    return datetime.now(UTC).date()


# -- the simulator, started ---------------------------------------------------------


@given("the simulator is running with ERP 1")
def step_running_with_erp(context):
    _start(context)


@given("the simulator is running with ERP 1, set to push price changes to a test's receiver")
def step_running_with_erp_pushing(context):
    _start(context, hub=True)


@given('ERP 1 is set to push price changes to "{address}"')
def step_erp_set_to_push_to(context, address):
    context.erp_hub_address = address
    context.erp_api.set_up(address)


@then("it says the setting for the hub's address is not a usable address, without showing the address")
def step_says_hub_address_unusable(context):
    said = context.simulator_exit.stderr
    problems = context.erp_api.hub_address_refusal_problems(said, context.erp_hub_address)
    assert not problems, "the refusal is not as expected (%s); it said:\n%s" % ("; ".join(problems), said)


# -- a test, through the control API ----------------------------------------------


@given("a test has changed the {name}'s price from {old:Amount} to {new:Amount} rupees after a time it noted")
def step_test_has_changed_after_noted_time(context, name, old, new):
    _start(context)
    record = context.erp_api.price_record_of(context.erp_api.product_named(name), old)
    # The time noted is a whole second, so the read sends it as the ERP's filter does;
    # the change waits until the clock has passed it.
    noted = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=1)
    while datetime.now(UTC) <= noted:
        time.sleep(0.05)
    context.erp_program.changed_since = noted
    context.erp_api.change_price(record, new)


@given('a test has added the product {product:AnyProduct} "{name}" to ERP 1')
def step_test_has_added_product(context, product, name):
    _start(context)
    context.erp_api.add_product(product, name)


@given("a test has deleted every product of ERP 1")
def step_test_has_deleted_every_product(context):
    _start(context)
    context.erp_api.delete_every_product()


@when("a test changes the {name}'s price from {old:Amount} to {new:Amount} rupees")
def step_test_changes_price(context, name, old, new):
    record = context.erp_api.price_record_of(context.erp_api.product_named(name), old)
    context.erp_api.change_price(record, new)


@given("a test has since changed that price to {amount:Amount} rupees")
def step_test_has_since_changed(context, amount):
    context.erp_api.change_price(context.erp_program.price.record, amount)


@given("a test has switched on {scenario}, for ERP 1")
def step_test_has_switched_on(context, scenario):
    _start(context)
    context.erp_api.switch_on(scenario)


@when("a test makes {rounds:d} rounds of automatic changes, adding {adds:d} prices each round")
def step_test_makes_rounds(context, rounds, adds):
    context.erp_rounds_from = _today_utc()
    context.erp_api.make_rounds_adding(rounds, adds)


@when(
    "a test makes a round of automatic changes that adds {adds:d} entry of each kind, changes {changes:d} "
    "and deletes {deletes:d} of each kind"
)
def step_test_makes_round(context, adds, changes, deletes):
    context.erp_api.make_round(adds, changes, deletes)


# -- a program, signing in and reading ------------------------------------------------


@when("a program reads the products through the read iFlow without signing in")
def step_program_reads_without_signing_in(context):
    context.erp_program.read_products()


@when("a program signs in and reads the products through the read iFlow")
def step_program_reads_products(context):
    context.erp_program.sign_in()
    context.erp_program.read_products()


@when("a program signs in, reads the products through the read iFlow and follows {product:AnyProduct}'s link")
def step_program_follows_link(context, product):
    context.erp_program.sign_in()
    context.erp_program.read_products()
    context.erp_program.follow_link_of(product)


@when("a program signs in and reads the prices through the read iFlow")
def step_program_reads_prices(context):
    context.erp_program.sign_in()
    context.erp_program.read_prices()


@when("a program signs in and reads the prices changed since that time through the read iFlow")
def step_program_reads_changes(context):
    context.erp_program.sign_in()
    context.erp_program.read_prices_changed_since(context.erp_program.changed_since)


@when('a program signs in and reads {product:Product} through the read iFlow, naming "{source}" as its source')
def step_program_reads_product_naming_source(context, product, source):
    context.erp_program.sign_in()
    context.erp_read_product = product
    context.erp_program.read_product(product, source=source)


@when("a program signs in and reads the business partners through the read iFlow")
def step_program_reads_business_partners(context):
    context.erp_program.sign_in()
    context.erp_program.read_business_partners()


@when("a program signs in and fetches a security token to change {product:Product}'s price")
def step_program_fetches_token(context, product):
    context.erp_program.sign_in()
    record = context.erp_api.price_record_of(product, _price_today(context, product))
    context.erp_program.fetch_security_token(record)


def _price_today(context, product):
    """The amount of `product`'s price in force today, as the control API shows it."""
    today = _today_utc().isoformat()
    for price in context.erp_api.prices():
        if price.get(MATERIAL) == product and price.get(VALID_FROM) <= today <= price.get(VALID_TO):
            return str(price[AMOUNT])
    raise AssertionError("ERP 1 holds no price for %s in force today" % product)


@when("a program signs in and reads {product:Product} with its details through the read iFlow")
def step_program_reads_product_details(context, product):
    context.erp_program.sign_in()
    context.erp_program.read_product_with_details(product)


@when("a program signs in and reads the products after {product:Product} through the read iFlow, in the order of "
      "their numbers")  # fmt: skip
def step_program_reads_products_after(context, product):
    context.erp_program.sign_in()
    context.erp_program.read_products_after(product)


@when("a program signs in and asks the read iFlow about itself")
def step_program_asks_iflow(context):
    context.erp_program.sign_in()
    context.erp_program.ask_iflow_about_itself()


# -- a program, changing a price ---------------------------------------------------------


@given(
    "a program has signed in, fetched a security token and read {product:Product}'s price of {amount:Amount} rupees "
    "with its version"
)
def step_program_has_token_and_version(context, product, amount):
    _start(context)
    program = context.erp_program
    program.sign_in()
    price = program.read_price_with_version(product, amount)
    answer = program.fetch_security_token(price.record)
    assert program.security_token, "the program could not fetch a security token: %r" % answer


@given("a program has signed in and read {product:Product}'s price of {amount:Amount} rupees with its version")
def step_program_has_version(context, product, amount):
    _start(context)
    context.erp_program.sign_in()
    context.erp_program.read_price_with_version(product, amount)


@when(
    "the program changes that price to {amount:Amount} rupees through the write iFlow, sending the token and the version"
)
def step_program_changes_price(context, amount):
    context.erp_program.change_price(amount)


@when(
    "the program changes that price to {amount:Amount} rupees through the write iFlow, "
    "sending the version but no security token"
)
def step_program_changes_price_without_token(context, amount):
    context.erp_program.change_price(amount, with_token=False)


# -- what the program is told ----------------------------------------------------------


@then("it is told it must sign in, and does not get {product:Product}")
def step_told_to_sign_in(context, product):
    answer = context.erp_program.last
    assert answer.status == UNAUTHORIZED, "expected to be told to sign in (401), the program got %r" % answer
    assert not answer.mentions(product), "expected no %s, the program got %r" % (product, answer)


@then('it gets {count:d} products, among them {product:Product} "{name}"')
def step_gets_products(context, count, product, name):
    answer = context.erp_program.last
    assert answer.status == OK, "the products could not be read: %r" % answer
    products = answer.results()
    assert len(products) == count, "expected %d products, the program got %d: %r" % (count, len(products), answer)
    found = [one for one in products if one.get(PRODUCT) == product and one.get(DESCRIPTION) == name]
    assert found, "expected %s %r among the products, the program got %r" % (product, name, answer)


@then('it gets {product:AnyProduct} "{name}"')
def step_gets_product(context, product, name):
    answer = context.erp_program.last
    entity = answer.entity() if answer.status == OK else None
    assert entity is not None and entity.get(PRODUCT) == product and entity.get(DESCRIPTION) == name, (
        "expected %s %r, the program got %r" % (product, name, answer)
    )


@then("it gets {product:Product}'s price of {amount:Amount} rupees, valid from {day:d} {month} {year:d} with no end")
def step_gets_price_valid_from(context, product, amount, day, month, year):
    answer = context.erp_program.last
    assert answer.status == OK, "the prices could not be read: %r" % answer
    starts = date(year, MONTHS[month], day)
    found = [
        price for price in answer.results()
        if price.get(MATERIAL) == product and amount_of(price.get(AMOUNT)) == Decimal(amount)
        and price.get(CURRENCY) == RUPEES
        and odata_date(price.get(VALID_FROM)) == starts and odata_date(price.get(VALID_TO)) == NO_END
    ]  # fmt: skip
    assert found, "expected %s's price of %s rupees from %s with no end, the program got %r" % (
        product,
        amount,
        starts,
        answer,
    )


@then(
    "a program reading the prices gets {count:d} new prices, each valid from today or a day up to {days:d} days ahead"
)
def step_new_prices_start_within(context, count, days):
    reader = _program_signed_in(context)
    answer = reader.read_prices()
    assert answer.status == OK, "the prices could not be read: %r" % answer
    new = [price for price in answer.results() if price.get(RECORD) not in context.erp_api.noted_prices]
    assert len(new) == count, "expected %d new prices, the program got %d: %r" % (count, len(new), new)
    earliest, latest = context.erp_rounds_from, _today_utc() + timedelta(days=days)
    outside = [price for price in new if not earliest <= (odata_date(price.get(VALID_FROM)) or date.min) <= latest]
    assert not outside, "expected each new price valid from %s to %s at the latest, these are not: %r" % (
        earliest,
        latest,
        outside,
    )


@then("a program reading the prices gets {fewer:d} prices fewer than before, none of them new")
def step_fewer_prices_none_new(context, fewer):
    answer = _program_signed_in(context).read_prices()
    assert answer.status == OK, "the prices could not be read: %r" % answer
    records = [price.get(RECORD) for price in answer.results()]
    before = context.erp_api.noted_prices
    new = [record for record in records if record not in before]
    assert not new, "expected no new price, the program got %r among %r" % (new, records)
    assert len(records) == len(before) - fewer, "expected %d prices (%d before), the program got %d: %r" % (
        len(before) - fewer,
        len(before),
        len(records),
        records,
    )


@then("it gets one price, {product:Product}'s at {amount:Amount} rupees")
def step_gets_one_price(context, product, amount):
    answer = context.erp_program.last
    assert answer.status == OK, "the prices changed could not be read: %r" % answer
    prices = answer.results()
    assert len(prices) == 1, "expected one price, the program got %d: %r" % (len(prices), answer)
    price = prices[0]
    assert price.get(MATERIAL) == product and amount_of(price.get(AMOUNT)) == Decimal(amount), (
        "expected %s's price at %s rupees, the program got %r" % (product, amount, price)
    )


@then("a program reading that price again gets {amount:Amount} rupees")
def step_reads_that_price_again(context, amount):
    record = context.erp_program.price.record
    answer = _program_signed_in(context).read_price(record)
    entity = answer.entity() if answer.status == OK else None
    assert entity is not None, "the price %s could not be read again: %r" % (record, answer)
    assert amount_of(entity.get(AMOUNT)) == Decimal(amount) and entity.get(CURRENCY) == RUPEES, (
        "expected the price %s at %s rupees, the program got %r" % (record, amount, answer)
    )


@then('it gets {product:Product} named "{name}" in English, with barcode {barcode:Digits}, tax classification '
      "{tax:Digits}, the sales area {first:SalesArea}, and the sales area {second:SalesArea} with the sales status "
      "{status:Digits}")  # fmt: skip
def step_gets_product_details(context, product, name, barcode, tax, first, second, status):  # noqa: PLR0913 - the words' parts
    answer = context.erp_program.last
    entity = answer.entity() if answer.status == OK else None
    assert entity is not None and entity.get(PRODUCT) == product, "expected %s, the program got %r" % (product, answer)
    details = program.ProductDetails.of(entity)
    assert details.names.get(program.ENGLISH) == name, "expected %r in English, got %r" % (name, details)
    assert details.barcodes == [barcode], "expected the barcode %s, got %r" % (barcode, details)
    assert details.tax_classes == [tax], "expected the tax classification %s, got %r" % (tax, details)
    assert details.sales_areas == {first: "", second: status}, "expected %s, and %s with the status %s, got %r" % (
        first, second, status, details)  # fmt: skip


@then("it gets {product:Product}'s price of {first:Amount} rupees in the sales area {first_area:SalesArea} and its "
      "price of {second:Amount} rupees in the sales area {second_area:SalesArea}")  # fmt: skip
def step_gets_prices_by_sales_area(context, product, first, first_area, second, second_area):
    answer = context.erp_program.last
    assert answer.status == OK, "the prices could not be read: %r" % answer
    held = program.prices_by_sales_area(answer, product)
    wanted = {(first_area, Decimal(first)), (second_area, Decimal(second))}
    assert wanted <= held, "expected %s's prices %r, the program got %r" % (product, wanted, held)


@then("it gets {first:Product} and {second:Product}, in that order")
def step_gets_products_in_order(context, first, second):
    answer = context.erp_program.last
    assert answer.status == OK, "the products could not be read: %r" % answer
    numbers = [one.get(PRODUCT) for one in answer.results()]
    assert numbers == [first, second], "expected %s and %s, the program got %r" % (first, second, numbers)


@then("it gets the version {version:IflowVersion}, and an allow-list that lets through the products and the prices")
def step_gets_version_and_allow_list(context, version):
    body = _iflow_about_itself(context, version)
    wanted = {program.READ_CALL % program.PRODUCTS, program.READ_CALL % program.PRICES}
    listed = set(body.get(program.ALLOW_LIST) or [])
    assert wanted <= listed, "expected the allow-list to let through %r, it lists %r" % (wanted, listed)


@then("it gets the version {version:IflowVersion}")
def step_gets_version(context, version):
    _iflow_about_itself(context, version)


def _iflow_about_itself(context, version):
    """What the read iFlow said about itself, once it is checked to say `version`."""
    answer = context.erp_program.last
    body = answer.json() if answer.status == OK else None
    assert isinstance(body, dict) and body.get(program.VERSION) == version, (
        "expected the version %s, the program got %r" % (version, answer))  # fmt: skip
    return body


@then("it is refused with the ERP's message that the user has no authorization for the products, the answer marked "
      "as from the ERP")  # fmt: skip
def step_refused_by_erp(context):
    answer = context.erp_program.last
    assert answer.status == FORBIDDEN, "expected a refusal (403), the program got %r" % answer
    assert program.NO_AUTHORIZATION in (answer.error_message() or ""), "expected %r, the program got %r" % (
        program.NO_AUTHORIZATION, answer)  # fmt: skip
    assert answer.header(program.SOURCE_HEADER) == program.FROM_SAP, "expected %s: %s, the program got %r" % (
        program.SOURCE_HEADER, program.FROM_SAP, answer)  # fmt: skip


@then("it is told the security token is missing or wrong")
def step_told_token_wrong(context):
    answer = context.erp_program.last
    assert answer.status == FORBIDDEN, "expected the change refused (403), the program got %r" % answer
    assert (answer.header(CSRF_HEADER) or "").lower() == CSRF_REQUIRED.lower(), (
        "expected to be told a security token is required (%s: %s), the program got %r"
        % (CSRF_HEADER, CSRF_REQUIRED, answer)
    )
    assert answer.mentions(CSRF_REFUSED_MESSAGE), "expected %r, the program got %r" % (CSRF_REFUSED_MESSAGE, answer)


@then("it is told the price has changed since it was read")
def step_told_price_changed(context):
    answer = context.erp_program.last
    assert answer.status == PRECONDITION_FAILED, "expected the change refused as stale (412), got %r" % answer
    body = answer.json()
    assert isinstance(body, dict) and "error" in body, "expected the ERP's error, the program got %r" % answer


@then("it is told the fetch failed, and gets no security token")
def step_told_fetch_failed(context):
    answer = context.erp_program.last
    assert answer.status == SERVER_ERROR, "expected the fetch to fail (500), the program got %r" % answer
    assert not answer.header(CSRF_HEADER), "expected no security token, the program got %r" % answer


@then("it is refused by the integration layer, and does not get {product:Product}")
def step_refused_by_cpi(context, product):
    _assert_refused_by_cpi(context.erp_program.last)
    assert not context.erp_program.last.mentions(product), "expected no %s, got %r" % (
        product,
        context.erp_program.last,
    )


@then("it is refused by the integration layer, and gets no business partners")
def step_refused_business_partners(context):
    answer = context.erp_program.last
    _assert_refused_by_cpi(answer)
    assert not answer.results(), "expected no business partners, the program got %r" % answer


def _assert_refused_by_cpi(answer):
    """The answer is the integration layer's own refusal: 403 in plain text, not an answer of the ERP's."""
    assert answer.status == FORBIDDEN, "expected a refusal (403), the program got %r" % answer
    kind = (answer.header("Content-Type") or "").lower()
    assert kind.startswith(PLAIN_TEXT), "expected the integration layer's plain-text refusal, the program got %s: %r" % (kind, answer)
    assert answer.json() is None, "expected the integration layer's plain answer, not the ERP's JSON: %r" % answer


# -- the hub's receiver, the events and the calls -------------------------------------------


@then(
    "within {seconds:d} seconds the receiver gets a price change for {product:Product} at {amount:Amount} rupees, "
    "marked as coming from ERP 1"
)
def step_receiver_gets_price_change(context, seconds, product, amount):
    def is_the_change(push):
        body = push.json() or {}
        return (
            body.get("event") == PRICE_CHANGED
            and body.get("material") == product
            and amount_of(body.get("amount")) == Decimal(amount)
        )

    push = context.hub_receiver.wait_for(is_the_change, seconds)
    assert push is not None, "expected a price change for %s at %s within %d s, the receiver got %r" % (
        product,
        amount,
        seconds,
        context.hub_receiver.pushes(),
    )
    assert push.header("X-Fcon-Source") == ERP_SOURCE, "expected X-Fcon-Source: %s, the push was %r" % (
        ERP_SOURCE,
        push,
    )
    assert (push.json() or {}).get("currency") == RUPEES, "expected the amount in rupees, the push was %r" % push
    context.erp_pushed_keys = (push.json().get("condition_record"),)


@then("within {seconds:d} seconds the receiver gets an event naming {product:Product}'s {condition} price in the sales "
      "area {area:SalesArea} from {day:d} {month} {year:d}, marked as coming from ERP 1 and signed with the webhook "
      "secret")  # fmt: skip
def step_receiver_gets_event(context, seconds, product, condition, area, day, month, year):  # noqa: PLR0913 - the words' parts
    key = context.erp_api.push_key(product, area, condition, date(year, MONTHS[month], day))

    def is_the_event(push):
        return (push.json() or {}).get(api.PUSH_KEY) == key

    push = context.hub_receiver.wait_for(is_the_event, seconds)
    assert push is not None, "expected an event naming %s within %d s, the receiver got %r" % (
        key, seconds, context.hub_receiver.pushes())  # fmt: skip
    body = push.json()
    marked = (body.get(api.PUSH_SOURCE), body.get(api.PUSH_TYPE), push.header(api.SOURCE_HEADER))
    assert marked == (api.ERP_SOURCE, api.PRICE_CHANGED, api.ERP_SOURCE), (
        "expected an event %s from %s (and %s: %s), the push was %r"
        % (api.PRICE_CHANGED, api.ERP_SOURCE, api.SOURCE_HEADER, api.ERP_SOURCE, push))  # fmt: skip
    missing = [field for field in (api.PUSH_ID, api.PUSH_TIME) if not body.get(field)]
    assert not missing, "expected the event to give its %s, the push was %r" % (" and ".join(missing), push)
    assert push.signed_with(api.WEBHOOK_SECRET), "expected the push signed with the webhook secret: %r" % push
    context.erp_pushed_keys = (key, context.erp_api.record_of_push_key(key))


@then("a test reading the events ERP 1 sent gets that price change, with the receiver's answer")
def step_test_reads_events(context):
    keys = context.erp_pushed_keys
    event, events = context.erp_api.event_within(keys, context.hub_receiver.answer(), EVENT_RECORDED_WITHIN_S)
    assert event is not None, "expected the price change of %s with the answer %r, the test read %r" % (
        keys,
        context.hub_receiver.answer(),
        events,
    )


@then("the control page shows that price change among the events ERP 1 sent, with the receiver's answer")
def step_page_shows_event(context):
    keys = context.erp_pushed_keys
    shown, rows = context.erp_page.shows_event(PRICE_CHANGED, keys, context.hub_receiver.answer())
    assert shown, "expected the price change of %s with the answer %r, the page shows %r" % (
        keys,
        context.hub_receiver.answer(),
        rows,
    )
    problems = context.erp_page.accessibility_problems()
    assert not problems, "the control page has accessibility problems:\n%s" % "\n".join(problems)


@then('a test reading ERP 1\'s calls gets that read of {product:Product}, from "{source}"')
def step_test_reads_calls(context, product, source):
    answer = context.erp_program.last
    assert answer.status == OK, "the read of %s was not answered OK: %r" % (product, answer)
    calls = context.erp_api.calls_ending("A_Product('%s')" % product)
    sources = [context.erp_api.source_of(call) for call in calls]
    assert source in sources, "expected the read of %s from %r, the calls of it name %r (all calls: %r)" % (
        product,
        source,
        sources,
        context.erp_api.calls()[:5],
    )


# -- postings: sales orders and goods movements (design decision 10) ----------------------


@given("a program has signed in and fetched a security token for ERP 1")
def step_program_has_token_for_postings(context):
    _start(context)
    program = context.erp_program
    program.sign_in()
    answer = program.fetch_security_token()
    assert program.security_token, "the program could not fetch a security token: %r" % answer


@given("a program has signed in to ERP 1")
def step_program_has_signed_in(context):
    _start(context)
    context.erp_program.sign_in()


@given("a test has then switched on {scenario}, for ERP 1")
def step_test_has_then_switched_on(context, scenario):
    context.erp_api.switch_on(scenario)


@when(
    'the program posts a sales order for {lines:Lines}, ordered as "{ordered_as}", through the write iFlow, '
    "sending the token"
)
def step_program_posts_sales_order_ordered_as(context, lines, ordered_as):
    context.erp_program.post_sales_order(lines, ordered_as)


@when("the program posts a sales order for {lines:Lines} through the write iFlow, sending the token")
def step_program_posts_sales_order(context, lines):
    context.erp_program.post_sales_order(lines, DEFAULT_ORDERED_AS)


@when("the program posts a sales order for {lines:Lines} through the write iFlow, sending no security token")
def step_program_posts_sales_order_without_token(context, lines):
    context.erp_program.post_sales_order(lines, DEFAULT_ORDERED_AS, with_token=False)


@when(
    "the program posts a goods issue of {quantity:d} {unit} of {product:Product} from plant {plant}, "
    "storage location {location}, with movement type {movement}, through the write iFlow, sending the token"
)
def step_program_posts_goods_issue(context, quantity, unit, product, plant, location, movement):
    context.erp_program.post_goods_issue(quantity, unit, product, (plant, location), movement)


def _items_of(entity, navigation):
    """The items an OData V2 entity holds under `navigation` (`{"results": [...]}`), or []."""
    items = (entity or {}).get(navigation)
    results = items.get("results") if isinstance(items, dict) else None
    return results if isinstance(results, list) else []


def _is_line(item, quantity_and_unit, product, fields):
    """Whether `item` is for `quantity` `unit` of `product`, its quantity and unit in `fields`."""
    quantity, unit = quantity_and_unit
    quantity_field, unit_field = fields
    return (
        item.get(MATERIAL) == product
        and amount_of(item.get(quantity_field)) == Decimal(quantity)
        and item.get(unit_field) == unit
    )


@then("it is told the new sales order {number}, with item {item} for {quantity:d} {unit} of {product:Product}")
def step_told_new_sales_order(context, number, item, quantity, unit, product):
    answer = context.erp_program.last
    order = answer.entity() if answer.status == CREATED else None
    assert order is not None and order.get(SALES_ORDER) == number, (
        "expected the new sales order %s (201), the program got %r" % (number, answer)
    )
    items = _items_of(order, ORDER_ITEMS)
    found = [one for one in items if one.get(ORDER_ITEM) == item
             and _is_line(one, (quantity, unit), product, (ORDERED_QUANTITY, ORDERED_UNIT))]  # fmt: skip
    assert found, "expected item %s for %d %s of %s, the program got %r" % (item, quantity, unit, product, items)


@then(
    'a program reading sales order {number} with its items through the read iFlow gets "{ordered_as}" and '
    "{quantity:d} {unit} of {product:Product}"
)
def step_reads_sales_order(context, number, ordered_as, quantity, unit, product):
    answer = _program_signed_in(context).read_sales_order(number)
    order = answer.entity() if answer.status == OK else None
    assert order is not None and order.get(ORDERED_AS) == ordered_as, (
        "expected sales order %s ordered as %r, the program got %r" % (number, ordered_as, answer)
    )
    items = _items_of(order, ORDER_ITEMS)
    assert any(_is_line(one, (quantity, unit), product, (ORDERED_QUANTITY, ORDERED_UNIT)) for one in items), (
        "expected %d %s of %s among its items, the program got %r" % (quantity, unit, product, items)
    )


@then(
    'a test reading what ERP 1 holds gets sales order {number} for "{ordered_as}", and its item for '
    "{quantity:d} {unit} of {product:Product}"
)
def step_test_reads_sales_order(context, number, ordered_as, quantity, unit, product):
    orders = [one for one in context.erp_api.held(SALES_ORDERS) if one.get(SALES_ORDER) == number]
    assert orders and orders[0].get(ORDERED_AS) == ordered_as, "expected sales order %s for %r, ERP 1 holds %r" % (
        number,
        ordered_as,
        context.erp_api.held(SALES_ORDERS),
    )
    items = [one for one in context.erp_api.sent(SALES_ORDER_ITEMS) if one.get(SALES_ORDER) == number]
    assert any(_is_line(one, (quantity, unit), product, (ORDERED_QUANTITY, ORDERED_UNIT)) for one in items), (
        "expected an item for %d %s of %s, ERP 1 was sent %r" % (quantity, unit, product, items)
    )


@then(
    "it is told the new material document {number} of this year, with item {item} for {quantity:d} {unit} "
    "of {product:Product}"
)
def step_told_new_material_document(context, number, item, quantity, unit, product):
    answer = context.erp_program.last
    document = answer.entity() if answer.status == CREATED else None
    assert document is not None and document.get(MATERIAL_DOCUMENT) == number, (
        "expected the new material document %s (201), the program got %r" % (number, answer)
    )
    year = str(_today_utc().year)
    assert document.get(DOCUMENT_YEAR) == year, "expected the year %s, the program got %r" % (year, answer)
    items = _items_of(document, DOCUMENT_ITEMS)
    found = [one for one in items if one.get(DOCUMENT_ITEM) == item
             and _is_line(one, (quantity, unit), product, (MOVED_QUANTITY, MOVED_UNIT))]  # fmt: skip
    assert found, "expected item %s for %d %s of %s, the program got %r" % (item, quantity, unit, product, items)


@then(
    "a program reading material document {number} of this year with its items through the read iFlow gets "
    "movement type {movement} for {quantity:d} {unit} of {product:Product} from plant {plant}"
)
def step_reads_material_document(context, number, movement, quantity, unit, product, plant):
    answer = _program_signed_in(context).read_material_document(str(_today_utc().year), number)
    document = answer.entity() if answer.status == OK else None
    assert document is not None, "expected material document %s, the program got %r" % (number, answer)
    items = _items_of(document, DOCUMENT_ITEMS)
    found = [one for one in items if one.get(MOVEMENT_TYPE) == movement and one.get(PLANT) == plant
             and _is_line(one, (quantity, unit), product, (MOVED_QUANTITY, MOVED_UNIT))]  # fmt: skip
    assert found, "expected movement type %s for %d %s of %s from plant %s, the program got %r" % (
        movement,
        quantity,
        unit,
        product,
        plant,
        items,
    )


@then("a test reading what ERP 1 holds gets material document {number}, and its item for {quantity:d} {unit} "
      "of {product:Product}")  # fmt: skip
def step_test_reads_material_document(context, number, quantity, unit, product):
    documents = [one for one in context.erp_api.held(MATERIAL_DOCUMENTS) if one.get(MATERIAL_DOCUMENT) == number]
    assert documents, "expected material document %s, ERP 1 holds %r" % (
        number,
        context.erp_api.held(MATERIAL_DOCUMENTS),
    )
    items = [one for one in context.erp_api.sent(MATERIAL_DOCUMENT_ITEMS) if one.get(MATERIAL_DOCUMENT) == number]
    assert any(_is_line(one, (quantity, unit), product, (MOVED_QUANTITY, MOVED_UNIT)) for one in items), (
        "expected an item for %d %s of %s, ERP 1 was sent %r" % (quantity, unit, product, items)
    )


@then("it is told the material {product:Product} does not exist")
def step_told_material_does_not_exist(context, product):
    answer = context.erp_program.last
    message = answer.error_message() or ""
    assert answer.status == BAD_REQUEST and product in message and "does not exist" in message, (
        "expected to be told the material %s does not exist (400), the program got %r" % (product, answer)
    )


@then("a program reading the sales orders through the read iFlow gets none")
def step_reads_no_sales_orders(context):
    answer = _program_signed_in(context).read_sales_orders()
    assert answer.status == OK, "the sales orders could not be read: %r" % answer
    assert not answer.results(), "expected no sales order, the program got %r" % answer


@then("it is told ERP 1 failed to answer the call")
def step_told_failed(context):
    answer = context.erp_program.last
    assert answer.status == SERVER_ERROR and answer.error_message(), (
        "expected the ERP's error for a failed call (500), the program got %r" % answer
    )


@then("a test reading what ERP 1 holds gets no sales order")
def step_test_reads_no_sales_order(context):
    orders = context.erp_api.held(SALES_ORDERS)
    assert not orders, "expected no sales order, ERP 1 holds %r" % orders
    items = context.erp_api.sent(SALES_ORDER_ITEMS)
    assert not items, "expected no sales order item, ERP 1 was sent %r" % items


# -- postings found by their reference, priced, and the token's session (sap-s4-cpi-writes) --------


@given('the program has posted a sales order for {lines:Lines}, ordered as "{ordered_as}", through the write iFlow')
def step_program_has_posted_order(context, lines, ordered_as):
    answer = context.erp_program.post_sales_order(lines, ordered_as)
    assert answer.status == CREATED, "the sales order was not posted: %r" % answer


@given("the program has posted a goods issue of {quantity:d} {unit} of {product:Product} with the reference document "
       '"{reference}" through the write iFlow')  # fmt: skip
def step_program_has_posted_goods_issue(context, quantity, unit, product, reference):
    answer = context.erp_program.post_goods_issue(quantity, unit, product, program.DEFAULT_PLACE,
                                                  program.DEFAULT_MOVEMENT_TYPE, reference=reference)  # fmt: skip
    assert answer.status == CREATED, "the goods issue was not posted: %r" % answer


@when('the program reads the sales orders ordered as "{reference}" through the write iFlow')
def step_program_reads_orders_by_reference(context, reference):
    context.erp_program.read_sales_orders_ordered_as(reference)


@when('the program reads the material documents with the reference document "{reference}" through the write iFlow')
def step_program_reads_documents_by_reference(context, reference):
    context.erp_program.read_material_documents_with_reference(reference)


@then("it gets sales order {number:Digits}")
def step_gets_sales_order(context, number):
    answer = context.erp_program.last
    found = [one.get(SALES_ORDER) for one in answer.results()] if answer.status == OK else None
    assert found == [number], "expected sales order %s, the program got %r" % (number, answer)


@then("it gets material document {number:Digits} of this year")
def step_gets_material_document(context, number):
    answer = context.erp_program.last
    found = [(one.get(MATERIAL_DOCUMENT), one.get(DOCUMENT_YEAR)) for one in answer.results()] if answer.status == OK else None
    assert found == [(number, str(_today_utc().year))], "expected material document %s of this year, the program got %r" % (
        number, answer)  # fmt: skip


@when('the program posts a sales order for {lines:Lines} at {amount:Amount} rupees each by the condition {condition}, '
      'ordered as "{ordered_as}", through the write iFlow, sending the token')  # fmt: skip
def step_program_posts_priced_order(context, lines, amount, condition, ordered_as):
    context.erp_program.post_sales_order(lines, ordered_as, price=(amount, condition))


@then("a program reading sales order {number:Digits} with its items and their prices gets item {item:Digits} for "
      "{quantity:d} {unit} of {product:Product}, priced {amount:Amount} rupees by the condition {condition}")  # fmt: skip
def step_reads_priced_order(context, number, item, quantity, unit, product, amount, condition):  # noqa: PLR0913 - the words' parts
    answer = _program_signed_in(context).read_sales_order_with_prices(number)
    order = answer.entity() if answer.status == OK else None
    assert order is not None, "expected sales order %s, the program got %r" % (number, answer)
    items = [(one.get(ORDER_ITEM), amount_of(one.get(ORDERED_QUANTITY)), one.get(ORDERED_UNIT), one.get(MATERIAL),
              program.pricing_of(one)) for one in _items_of(order, ORDER_ITEMS)]  # fmt: skip
    wanted = [(item, Decimal(quantity), unit, product, [(condition, Decimal(amount), RUPEES)])]
    assert items == wanted, "expected %r, sales order %s's items are %r" % (wanted, number, items)


@when("a program signs in and fetches a security token through the write iFlow")
def step_program_fetches_token_for_postings(context):
    context.erp_program.sign_in()
    context.erp_program.fetch_security_token()


@then("it gets the security token and a session to send back with it")
def step_gets_token_and_session(context):
    erp = context.erp_program
    assert erp.security_token, "the program got no security token: %r" % erp.last
    assert erp.has_session_cookie(), "the token came with no session (%s): %r" % (program.SESSION_COOKIE, erp.last)


@then("it is told the ERP did not answer in time")
def step_told_timed_out(context):
    answer = context.erp_program.last
    assert answer.status == program.GATEWAY_TIMEOUT, "expected the integration layer's timeout (504), got %r" % answer


@then('a test reading what ERP 1 holds gets sales order {number:Digits} for "{ordered_as}"')
def step_test_reads_order_for(context, number, ordered_as):
    held = context.erp_api.sales_orders_for(ordered_as)
    assert held == [number], "expected sales order %s for %r, ERP 1 holds %r" % (number, ordered_as, held)


@when("the program posts a sales order for {lines:Lines}, sending the token, is told the token is missing or wrong, "
      "fetches a new one and posts again with it")  # fmt: skip
def step_program_posts_after_new_token(context, lines):
    erp = context.erp_program
    refused = erp.post_sales_order(lines, DEFAULT_ORDERED_AS)
    assert refused.status == FORBIDDEN and (refused.header(CSRF_HEADER) or "").lower() == CSRF_REQUIRED.lower(), (
        "expected the token refused (403, %s: %s), the program got %r" % (CSRF_HEADER, CSRF_REQUIRED, refused))  # fmt: skip
    erp.fetch_security_token()
    assert erp.security_token, "the program could not fetch a new security token: %r" % erp.last
    erp.post_sales_order(lines, DEFAULT_ORDERED_AS)


@then("it is told the new sales order {number:Digits}")
def step_told_new_order(context, number):
    answer = context.erp_program.last
    order = answer.entity() if answer.status == CREATED else None
    assert order is not None and order.get(SALES_ORDER) == number, (
        "expected the new sales order %s (201), the program got %r" % (number, answer))  # fmt: skip
