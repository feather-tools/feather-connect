"""Steps of the sap-s4-cpi-connector capability (openspec/changes/connector-sap-s4-cpi): ERP 1, the
simulated SAP S/4HANA, read by the flow package "shop-flows" through the SAP S4 CPI connector
package and the connection "shop-erp" (pages/sap_project.py); ERP 1 changed, its failure
scenarios switched on and its call log read through its control API (pages/erp_control_api.py).

Testing the connection is a step shared with the connections scenarios (connections_steps.py),
which hands "shop-erp" to the SAP project once the scenario has set its read side; switching on
one of ERP 1's failure scenarios is the ERP 1 simulator's step (erp_steps.py).

The postings (openspec/changes/sap-s4-cpi-writes): the flow that posts the sales of "shop-erp"
sends a dataset of sales the scenario fills to the package's operations "sales_orders" and
"goods_movements" (pages/sap_project.py); what ERP 1 holds is read through its control API, and the
prices of a sales order's items through a program's read (pages/erp_program.py).

Every quoted value is a SapText: text with no quote in it. A sales area ("1000/10") is a
SapSalesArea; an amount ("349.00"), a SapAmount; a product number, a SapProduct; a day ("31
December 2029"), a SapDay; a code of digits kept as text (a barcode, "02"), a SapDigits; a sale's
invoice number ("INV-000001"), a SapInvoice; a unit of measure ("PC"), a SapUnit; a storage location
("101A"), a SapPlace; a condition type ("PPR0"), a SapCode."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import sap_erp_control_api as api
from pages import sap_erp_program as erp
from pages import sap_project as sp
from pages.connection_token import ERP_SYSTEM
from support import world

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")  # fmt: skip
NO_END = date(9999, 12, 31)  # how SAP says a price has no end
RUPEES = "INR"


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d{4}/\d{2}")
def _sales_area(text):
    """A sales area: a sales organisation and a distribution channel, "1000/10"."""
    return text


@parse.with_pattern(r"\d+\.\d{2}")
def _amount(text):
    """An amount in rupees: "349.00"."""
    return text


@parse.with_pattern(r"FG-\d+")
def _product(text):
    """A product number: "FG-1001"."""
    return text


@parse.with_pattern(r"\d{1,2} (?:%s) \d{4}" % "|".join(MONTHS))
def _day(text):
    """A day as the words write it: "31 December 2029"."""
    number, month, year = text.split(" ")
    return date(int(year), MONTHS.index(month) + 1, int(number))


@parse.with_pattern(r"\d+")
def _digits(text):
    """A code of digits, kept as text: a barcode, a tax classification, a sales status ("02")."""
    return text


@parse.with_pattern(r"\d+\.\d+\.\d+")
def _version(text):
    """An iFlow's version: "1.0.0"."""
    return text


@parse.with_pattern(r"INV-\d+")
def _invoice(text):
    """A sale's invoice number: "INV-000001"."""
    return text


@parse.with_pattern(r"[A-Z]{1,3}")
def _unit(text):
    """A unit of measure: "PC"."""
    return text


@parse.with_pattern(r"[0-9A-Z]{1,4}")
def _place(text):
    """A plant or a storage location: "1010", "101A"."""
    return text


@parse.with_pattern(r"[0-9A-Z]{4}")
def _code(text):
    """A condition type: "PPR0"."""
    return text


register_type(SapText=_text, SapSalesArea=_sales_area, SapAmount=_amount, SapProduct=_product, SapDay=_day,
              SapDigits=_digits, SapVersion=_version, SapInvoice=_invoice, SapUnit=_unit, SapPlace=_place,
              SapCode=_code)  # fmt: skip


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given_, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given_ == expected, "the suite's %s is %r, not %r" % (what, expected, given_)


def _project(context):
    return context.sap_project


def _open_connection_page(context):
    """The user's browser on the page of "shop-erp", signed in to the dashboard as an operator first, unless it is."""
    if context.world.pages.get(world.THE_USER) is None:
        context.dashboard.sign_in_operator()
    context.connection_page.open(sp.CONNECTION)
    return context.connection_page


def _prices_of(held, product, area):
    """The records of `product`'s prices in `area` among the prices held."""
    return [record for record in held.values() if record.get(sp.MATERIAL) == product and sp.sales_area(record) == area]


def _describe(records):
    """Prices as a failure message shows them: (amount, start, end, area, type) each."""
    return [(str(sp.amount(record)), sp.day(record, sp.VALID_FROM), sp.day(record, sp.VALID_TO), sp.sales_area(record),
             record.get(sp.PRICE_CONDITION)) for record in records]  # fmt: skip


# -- the connection's read side, and the flow package ----------------------------------------


@given('the read side of "{name:SapText}" has been set with client details ERP 1 accepts')
def step_read_side_set(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).use_read_side()


@given('the read side of "{name:SapText}" has been set with client details ERP 1 accepts, and its condition type set '
       "to {condition:SapText}")  # fmt: skip
def step_read_side_set_with_condition(context, name, condition):
    _is(name, sp.CONNECTION, "connection")
    _project(context).use_read_side(condition_type=condition)


@given('the flow reads the prices of "{name:SapText}" one slice per store, the store "{first:SapText}" in the sales '
       'area {first_area:SapSalesArea} and "{second:SapText}" in {second_area:SapSalesArea}')  # fmt: skip
def step_prices_by_store(context, name, first, first_area, second, second_area):
    _is(name, sp.CONNECTION, "connection")
    _project(context).prices_by_store({first: first_area, second: second_area})


@given('the prices of "{name:SapText}" take ERP 1\'s pushes, the webhook secret set in the hub and in ERP 1')
def step_prices_pushed(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).prices_pushed()
    _project(context).ensure_ready()


@given('the prices of "{name:SapText}" take ERP 1\'s pushes, and hold {product:SapProduct}\'s price of '
       "{price:SapAmount} rupees from {start:SapDay}")  # fmt: skip
def step_prices_pushed_and_held(context, name, product, price, start):
    _is(name, sp.CONNECTION, "connection")
    project = _project(context)
    project.prices_pushed()
    project.run(sp.PRICES)  # the comparison, run once, fills the prices
    held = [record for record in _prices_of(project.prices(), product, sp.PRICES_SALES_AREA)
            if sp.day(record, sp.VALID_FROM) == start.isoformat()]  # fmt: skip
    assert [sp.amount(record) for record in held] == [Decimal(price)], "the prices hold %r" % _describe(held)
    context.sap_price_start = (product, start)


@given('the products of "{name:SapText}" are compared in full on their schedule, and hold {product:SapProduct}')
def step_products_compared(context, name, product):
    _is(name, sp.CONNECTION, "connection")
    project = _project(context)
    project.products_compared()
    project.run(sp.PRODUCTS)  # the comparison, run once, fills the products
    assert product in project.products(), "the products hold %r" % sorted(project.products())


# -- runs --------------------------------------------------------------------------------------


@when('a run of the flow that reads the products of "{name:SapText}" ends')
def step_products_run(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).run_to_end(sp.PRODUCTS)


@when('a run of the flow that reads the prices of "{name:SapText}" ends')
def step_prices_run(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).run_to_end(sp.PRICES)


@when("a run of that flow ends")
def step_that_flow_run(context):
    _project(context).run(sp.PRICES)


@given('a run of the flow that reads the products of "{name:SapText}" has read the {count:d} products')
def step_products_read(context, name, count):
    _is(name, sp.CONNECTION, "connection")
    _project(context).run(sp.PRODUCTS)
    held = _project(context).products()
    assert len(held) == count, "the products hold %d: %r" % (len(held), sorted(held))


@when("the next run of that flow ends")
def step_next_products_run(context):
    if _project(context).posts_sales:  # the flow that posts the sales
        _project(context).post_sales()
    else:
        _project(context).run(sp.PRODUCTS)


@when('a run of the flow that reads the products of "{name:SapText}" ends, and then a run of the flow that reads its '
      "prices")  # fmt: skip
def step_products_then_prices(context, name):
    _is(name, sp.CONNECTION, "connection")
    context.sap_calls_from = datetime.now(UTC) - timedelta(seconds=1)  # the simulator's clock: the same machine's
    _project(context).run(sp.PRODUCTS)
    _project(context).run(sp.PRICES)


@when("the products' scheduled comparison runs")
def step_products_comparison(context):
    # Queued by hand, as the scheduler queues it: the flow's schedule never comes round in a scenario.
    _project(context).queue(sp.PRODUCTS)


@when("the prices' scheduled comparison runs")
def step_prices_comparison(context):
    _project(context).queue(sp.PRICES)


# -- ERP 1 changed by a test ---------------------------------------------------------------------


@given('a test has since renamed {product:SapProduct} "{name:SapText}" in ERP 1')
def step_renamed(context, product, name):
    context.erp_api.rename_product(product, name)


@given("a test has deleted {product:SapProduct} in ERP 1")
def step_product_deleted(context, product):
    context.erp_api.delete_product(product)


@given("a test has deleted that price in ERP 1")
def step_price_deleted(context):
    product, start = context.sap_price_start
    context.erp_api.delete_price(context.erp_api.price_record_from(product, start))


@given("a test has added {product:SapProduct}'s price of {price:SapAmount} rupees for the customer {customer:SapDigits} "
       "in the sales area {area:SapSalesArea}, from {start:SapDay}, in ERP 1")  # fmt: skip
def step_customer_price_added(context, product, price, customer, area, start):  # noqa: PLR0913 - the words' parts
    _project(context).simulator.start()
    fields = context.erp_api.customer_price(product, area, price, customer, start)
    context.erp_api.add_price(sp.CUSTOMER_PRICE_RECORD, fields)


@when("a test changes {product:SapProduct}'s price in the sales area {area:SapSalesArea} from {old:SapAmount} to "
      "{new:SapAmount} rupees in ERP 1")  # fmt: skip
def step_price_changed(context, product, area, old, new):
    context.erp_api.change_price(context.erp_api.price_record_in(product, area, old), new)


# -- what the datasets hold ----------------------------------------------------------------------


@then("the products hold {count:d} products")
def step_products_held(context, count):
    held = _project(context).products()
    assert len(held) == count, "the products hold %d: %r" % (len(held), sorted(held))


@then('{product:SapProduct} is "{name:SapText}", barcode {barcode:SapDigits} for the unit {unit:w}, with tax classification {tax:SapDigits}, '
      "sold in the sales area {first:SapSalesArea}, and in {second:SapSalesArea} with the sales status {status:SapDigits}")  # fmt: skip
def step_product_is(context, product, name, barcode, unit, tax, first, second, status):  # noqa: PLR0913 - the words' parts
    record = _project(context).products().get(product)
    assert record is not None, "the products hold no %s" % product
    barcodes = [(one.get(sp.BARCODE), one.get(sp.UNIT)) for one in record.get(sp.BARCODES) or []]
    assert (record.get(sp.DESCRIPTION), barcodes) == (name, [(barcode, unit)]), "%s is %r" % (product, record)
    taxes = [one.get(sp.TAX_CLASS) for one in record.get(sp.SALES_TAXES) or []]
    assert taxes == [tax], "%s's tax classifications are %r: %r" % (product, taxes, record)
    areas = {"%s/%s" % (one.get(sp.SALES_ORG), one.get(sp.CHANNEL)): one.get(sp.SALES_STATUS) or ""
             for one in record.get(sp.SALES_AREAS) or []}  # fmt: skip
    assert set(areas) == {first, second} and areas[second] == status, "%s's sales areas are %r" % (product, areas)


@then('the new version of the products holds one change, {product:SapProduct} named "{name:SapText}"')
def step_one_change(context, product, name):
    project = _project(context)
    changes = [record for version in project.new_versions(sp.PRODUCTS) for record in version.records]
    assert changes == [(product, "changed")], "the run's new versions hold the changes %r" % changes
    record = project.products().get(product) or {}
    assert record.get(sp.DESCRIPTION) == name, "%s is %r" % (product, record)


@then("the prices hold {product:SapProduct}'s prices in the sales area {area:SapSalesArea}: {first:SapAmount} rupees "
      "until {first_end:SapDay}, and {second:SapAmount} rupees from {second_start:SapDay} with no end")  # fmt: skip
def step_two_prices(context, product, area, first, first_end, second, second_start):  # noqa: PLR0913 - the words' parts
    held = _prices_of(_project(context).prices(), product, area)
    shown = sorted((sp.amount(record), sp.day(record, sp.VALID_TO), record.get(sp.CURRENCY)) for record in held)
    starts = {sp.day(record, sp.VALID_FROM) for record in held}
    wanted = sorted([(Decimal(first), first_end.isoformat(), RUPEES), (Decimal(second), NO_END.isoformat(), RUPEES)])
    assert shown == wanted and second_start.isoformat() in starts, "%s's prices in %s are %r" % (
        product, area, _describe(held))  # fmt: skip


@then("the prices hold {product:SapProduct}'s general price of {price:SapAmount} rupees in the sales area "
      "{area:SapSalesArea} from {start:SapDay}")  # fmt: skip
def step_general_price(context, product, price, area, start):
    held = [record for record in _prices_of(_project(context).prices(), product, area)
            if sp.day(record, sp.VALID_FROM) == start.isoformat() and not record.get(sp.SPECIAL_FOR)]  # fmt: skip
    assert [sp.amount(record) for record in held] == [Decimal(price)], "%s's general prices from %s in %s: %r" % (
        product, start, area, _describe(held))  # fmt: skip
    context.sap_general_price = held[0]


@then("beside it, its price of {price:SapAmount} rupees from the same day, special for the customer "
      "{customer:SapDigits}")  # fmt: skip
def step_special_price(context, price, customer):
    general = context.sap_general_price
    beside = [record for record in _prices_of(_project(context).prices(), general.get(sp.MATERIAL), sp.sales_area(general))
              if sp.day(record, sp.VALID_FROM) == sp.day(general, sp.VALID_FROM) and record.get(sp.SPECIAL_FOR)]  # fmt: skip
    found = [(sp.amount(record), record.get(sp.SPECIAL_FOR)) for record in beside]
    assert found == [(Decimal(price), {sp.CUSTOMER: customer})], "the special prices beside it: %r" % (
        [(record.get(sp.PRICE_KEY), record.get(sp.SPECIAL_FOR), str(sp.amount(record))) for record in beside],)  # fmt: skip
    assert beside[0].get(sp.PRICE_KEY) != general.get(sp.PRICE_KEY), "both prices have the key %s" % general.get(sp.PRICE_KEY)


@then("the prices hold one price, {product:SapProduct}'s {condition:SapText} price of {price:SapAmount} rupees in the "
      "sales area {area:SapSalesArea}")  # fmt: skip
def step_one_price(context, product, condition, price, area):
    held = list(_project(context).prices().values())
    found = [(record.get(sp.MATERIAL), record.get(sp.PRICE_CONDITION), sp.amount(record), record.get(sp.CURRENCY),
              sp.sales_area(record)) for record in held]  # fmt: skip
    assert found == [(product, condition, Decimal(price), RUPEES, area)], "the prices hold %r" % _describe(held)


@then('the slice "{first:SapText}" holds {product:SapProduct}\'s two prices in {area:SapSalesArea}, and the slice '
      '"{second:SapText}" holds its price of {price:SapAmount} rupees')  # fmt: skip
def step_slices_hold(context, first, product, area, second, price):
    slices = _project(context).prices_by_slice()
    north = [record for record in (slices.get(first) or {}).values() if record.get(sp.MATERIAL) == product]
    south = [record for record in (slices.get(second) or {}).values() if record.get(sp.MATERIAL) == product]
    assert len(north) == 2 and all(sp.sales_area(record) == area for record in north), (
        "the slice %s holds %s's prices %r" % (first, product, _describe(north)))  # fmt: skip
    assert [sp.amount(record) for record in south] == [Decimal(price)], "the slice %s holds %s's prices %r" % (
        second, product, _describe(south))  # fmt: skip


@then("within {seconds:d} seconds the prices hold {product:SapProduct}'s price of {price:SapAmount} rupees in the "
      "sales area {area:SapSalesArea}")  # fmt: skip
def step_price_held_within(context, seconds, product, price, area):
    key = context.erp_api.key_of_price(context.erp_api.price_record_in(product, area, price))
    _ok(_project(context).price_within(key, price, seconds))


@then("within {seconds:d} seconds {product:SapProduct} is deleted from the products")
def step_product_deleted_within(context, seconds, product):
    _ok(_project(context).deleted_within(sp.PRODUCTS, product, seconds))


@then("within {seconds:d} seconds {product:SapProduct}'s price from {start:SapDay} is deleted from the prices")
def step_price_deleted_within(context, seconds, product, start):
    key = context.erp_api.push_key(product, sp.PRICES_SALES_AREA, sp.DEFAULT_CONDITION_TYPE, start)
    _ok(_project(context).deleted_within(sp.PRICES, key, seconds))


# -- ERP 1's call log, and refused reads --------------------------------------------------------


@then("every call ERP 1 answered for those runs was a read through the read iFlow, of the products or the prices")
def step_only_reads(context):
    calls = context.erp_api.calls_since(context.sap_calls_from)
    data_calls = [call for call in calls if not context.erp_api.is_sign_in(call)]
    assert data_calls, "ERP 1 answered no call for those runs: %r" % calls
    others = [call for call in data_calls if not context.erp_api.is_read_of(call, (erp.PRODUCTS, erp.PRICES, erp.PRICE_RECORDS))]
    assert not others, "ERP 1 answered calls other than reads of the products or prices: %r" % others


@then("the read fails, saying SAP Integration Suite refused reading the products, because its allow-list does not let "
      "the call through")  # fmt: skip
def step_refused_by_cpi(context):
    _ok(_project(context).read_failed_saying(sp.CPI_REFUSED_ALLOW_LIST % sp.PRODUCTS))


@then("the read fails, saying SAP refused reading the products, with SAP's message that the user has no authorization "
      "for the products")  # fmt: skip
def step_refused_by_sap(context):
    _ok(_project(context).read_failed_saying(sp.SAP_REFUSED % sp.PRODUCTS, erp.NO_AUTHORIZATION))


# -- testing the connection ------------------------------------------------------------------------


@then('the test says OK, with the read side signed in, the streams "{first:SapText}" and "{second:SapText}" read, and '
      "the write side not configured")  # fmt: skip
def step_test_ok(context, first, second):
    _is((first, second), (sp.PRODUCTS, sp.PRICES), "SAP package's streams")
    commands = context.connections
    lines = {commands.side_part(sp.READ): cc.LINE_OK, commands.stream_part(first): cc.LINE_OK,
             commands.stream_part(second): cc.LINE_OK, commands.side_part(sp.WRITE): cc.LINE_NOT_CONFIGURED}  # fmt: skip
    _ok(commands.test_said_ok_with(lines))


@then("the test fails, saying the iFlow is version {have:SapVersion} and the package needs {need:SapVersion}, and to "
      "import the archive of this package version")  # fmt: skip
def step_test_fails_old_iflow(context, have, need):
    _ok(context.connections.test_failed_saying(sp.OLD_IFLOW % (have, need)))


# -- the iFlow archive --------------------------------------------------------------------------------


@when("the developer builds the iFlow archive of the SAP S4 CPI package")
def step_builds_archive(context):
    project = _project(context)
    context.sap_archive = project.build_iflow()
    context.sap_allow_lists = project.allow_lists(context.sap_archive)


@then("the archive's read entry point lets through the products, the prices and SAP's account of what each API holds")
def step_archive_read_list(context):
    listed = context.sap_allow_lists[sp.READ_ALLOW_LIST]
    assert listed == sp.READ_CALLS, "the read entry point lets through %r, not %r" % (sorted(listed), sorted(sp.READ_CALLS))


@then("its write entry point lets nothing through")
def step_archive_write_list(context):
    listed = context.sap_allow_lists[sp.WRITE_ALLOW_LIST]
    assert not listed, "the write entry point lets through %r" % sorted(listed)


# -- the postings: the write side, the sales to post, runs -------------------------------------------


def _held_order(context, number, invoice):
    """Fails the step unless ERP 1 holds sales order `number`, and no other, for the sale `invoice`."""
    held = context.erp_api.sales_orders_for(invoice)
    assert held == [number], "expected sales order %s for %s, ERP 1 holds %r" % (number, invoice, held)


def _lines_are(context, number, quantity, unit, product):
    """Fails the step unless ERP 1 was sent sales order `number`'s items as one for `quantity` `unit` of `product`."""
    lines = context.erp_api.order_lines(number)
    assert lines == [(Decimal(quantity), unit, product)], "sales order %s's items are %r" % (number, lines)


@given('the write side of "{name:SapText}" has been set with client details ERP 1 accepts')
def step_write_side_set(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).use_write_side()


@given("the sales to post hold the sale {invoice:SapInvoice} of {quantity:d} {unit:SapUnit} of {product:SapProduct}")
def step_sales_hold(context, invoice, quantity, unit, product):
    _project(context).hold_sales(sp.sale(invoice, [(quantity, unit, product)]))


@given("the sales to post hold the sale {invoice:SapInvoice} of {quantity:d} {unit:SapUnit} of {product:SapProduct}, "
       "charged {price:SapAmount} rupees each as the condition {condition:SapCode}")  # fmt: skip
def step_sales_hold_charged(context, invoice, quantity, unit, product, price, condition):  # noqa: PLR0913 - the words' parts
    _project(context).hold_sales(sp.sale(invoice, [(quantity, unit, product)], price=(price, condition)))


@given("the sales to post hold the sale {invoice:SapInvoice} of {quantity:d} {unit:SapUnit} of {product:SapProduct}, "
       "from plant {plant:SapPlace}, storage location {location:SapPlace}")  # fmt: skip
def step_sales_hold_from(context, invoice, quantity, unit, product, plant, location):  # noqa: PLR0913 - the words' parts
    _project(context).hold_sales(sp.sale(invoice, [(quantity, unit, product)], place=(plant, location)))


@given("the sales to post hold the sale {invoice:SapInvoice} of {quantity:d} {unit:SapUnit} of {product:SapProduct}, "
       "and the sale {other:SapInvoice} of {other_quantity:d} {other_unit:SapUnit} of {other_product:SapProduct}")  # fmt: skip
def step_sales_hold_two(context, invoice, quantity, unit, product, other, other_quantity, other_unit, other_product):  # noqa: PLR0913 - the words' parts
    _project(context).hold_sales(sp.sale(invoice, [(quantity, unit, product)]),
                                 sp.sale(other, [(other_quantity, other_unit, other_product)]))  # fmt: skip


@given('a test has posted sales order {number:SapDigits} for "{invoice:SapText}" in ERP 1')
def step_test_posted_order(context, number, invoice):
    _project(context).simulator.start()
    _ok(erp.ErpProgram(context.simulator).posted_sales_order(number, sp.TEST_ORDER_LINES, invoice))


@given('a run of the flow that posts the sales of "{name:SapText}" has posted the sale {invoice:SapInvoice} of '
       "{quantity:d} {unit:SapUnit} of {product:SapProduct} as sales order {number:SapDigits}")  # fmt: skip
def step_sale_posted(context, name, invoice, quantity, unit, product, number):  # noqa: PLR0913 - the words' parts
    _is(name, sp.CONNECTION, "connection")
    project = _project(context)
    project.hold_sales(sp.sale(invoice, [(quantity, unit, product)]))
    project.post_sales()
    _ok(project.posted_as(invoice, number))


@given("the sale {invoice:SapInvoice} has since changed to {quantity:d} {unit:SapUnit} of {product:SapProduct}")
def step_sale_changed(context, invoice, quantity, unit, product):
    _project(context).hold_sales(sp.sale(invoice, [(quantity, unit, product)]))


@when('a run of the flow that posts the sales of "{name:SapText}" ends')
def step_posting_run(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).post_sales()


# -- the postings: what ERP 1 holds ------------------------------------------------------------------


@then('ERP 1 holds sales order {number:SapDigits} for "{invoice:SapText}", with {quantity:d} {unit:SapUnit} of '
      "{product:SapProduct}")  # fmt: skip
def step_holds_order(context, number, invoice, quantity, unit, product):
    _held_order(context, number, invoice)
    _lines_are(context, number, quantity, unit, product)


@then('ERP 1 holds sales order {number:SapDigits} for "{invoice:SapText}", still with {quantity:d} {unit:SapUnit} of '
      "{product:SapProduct}")  # fmt: skip
def step_holds_order_still(context, number, invoice, quantity, unit, product):
    _held_order(context, number, invoice)
    _lines_are(context, number, quantity, unit, product)


@then('ERP 1 holds sales order {number:SapDigits} for "{invoice:SapText}", its item for {quantity:d} {unit:SapUnit} of '
      "{product:SapProduct} priced {price:SapAmount} rupees by the condition {condition:SapCode}")  # fmt: skip
def step_holds_order_priced(context, number, invoice, quantity, unit, product, price, condition):  # noqa: PLR0913 - the words' parts
    _held_order(context, number, invoice)
    reader = erp.ErpProgram(context.simulator)
    reader.sign_in()
    answer = reader.read_sales_order_with_prices(number)
    order = answer.entity() if answer.status == erp.OK else None
    assert order is not None, "sales order %s could not be read: %r" % (number, answer)
    items = [(erp.amount_of(item.get(erp.ORDERED_QUANTITY)), item.get(erp.ORDERED_UNIT), item.get(erp.MATERIAL),
              erp.pricing_of(item)) for item in (order.get(erp.ORDER_ITEMS) or {}).get("results") or []]  # fmt: skip
    wanted = [(Decimal(quantity), unit, product, [(condition, Decimal(price), RUPEES)])]
    assert items == wanted, "sales order %s's items are %r" % (number, items)


@then('ERP 1 holds sales order {number:SapDigits} for "{invoice:SapText}", and none for "{other:SapText}"')
def step_holds_order_and_none(context, number, invoice, other):
    _held_order(context, number, invoice)
    held = context.erp_api.sales_orders_for(other)
    assert not held, "expected no sales order for %s, ERP 1 holds %r" % (other, held)


@then('ERP 1 holds one sales order for "{invoice:SapText}", sales order {number:SapDigits}')
def step_holds_one_order(context, invoice, number):
    _held_order(context, number, invoice)


@then('ERP 1 holds one sales order for "{invoice:SapText}", sales order {number:SapDigits}, and one material document '
      "for it, {document:SapDigits}")  # fmt: skip
def step_holds_one_order_and_document(context, invoice, number, document):
    _held_order(context, number, invoice)
    documents = [one.get(api.MATERIAL_DOCUMENT) for one in context.erp_api.material_documents_for(invoice)]
    assert documents == [document], "expected material document %s for %s, ERP 1 holds %r" % (document, invoice, documents)


@then('ERP 1 holds material document {number:SapDigits} for "{invoice:SapText}", a goods issue of {quantity:d} '
      "{unit:SapUnit} of {product:SapProduct} from plant {plant:SapPlace}, storage location {location:SapPlace}, with "
      "movement type {movement:SapDigits}")  # fmt: skip
def step_holds_document(context, number, invoice, quantity, unit, product, plant, location, movement):  # noqa: PLR0913 - the words' parts
    documents = context.erp_api.material_documents_for(invoice)
    numbers = [one.get(api.MATERIAL_DOCUMENT) for one in documents]
    assert numbers == [number], "expected material document %s for %s, ERP 1 holds %r" % (number, invoice, documents)
    assert context.erp_api.is_goods_issue(documents[0]), "material document %s is no goods issue: %r" % (
        number, documents[0])  # fmt: skip
    lines = context.erp_api.movement_lines(number)
    wanted = [(Decimal(quantity), unit, product, plant, location, movement)]
    assert lines == wanted, "material document %s's items are %r" % (number, lines)


@then("ERP 1 holds no sales order")
def step_holds_no_order(context):
    held = context.erp_api.held(api.SALES_ORDERS)
    assert not held, "expected no sales order, ERP 1 holds %r" % held


@then("ERP 1 holds no material document")
def step_holds_no_document(context):
    held = context.erp_api.held(api.MATERIAL_DOCUMENTS)
    assert not held, "expected no material document, ERP 1 holds %r" % held


# -- the postings: what the deliveries say ------------------------------------------------------------


@then("the delivery says {invoice:SapInvoice} was posted as sales order {number:SapDigits}")
def step_delivery_posted(context, invoice, number):
    _ok(_project(context).posted_as(invoice, number))


@then("the delivery says {invoice:SapInvoice} was refused, with SAP's message that the material {product:SapProduct} "
      "does not exist")  # fmt: skip
def step_delivery_refused_material(context, invoice, product):
    _ok(_project(context).refused_saying(invoice, (product, sp.NO_SUCH_MATERIAL)))


@then("the delivery says {invoice:SapInvoice} was refused, because it was posted as sales order {number:SapDigits} and "
      "is changed or cancelled in SAP")  # fmt: skip
def step_delivery_refused_posted(context, invoice, number):
    _ok(_project(context).refused_saying(invoice, (sp.POSTED_ALREADY % number,)))


@then("the delivery of the goods movements says {invoice:SapInvoice} was refused, because SAP's reference document "
      "holds at most 16 characters")  # fmt: skip
def step_delivery_refused_reference(context, invoice):
    _ok(_project(context).refused_saying(invoice, (sp.REFERENCE_TOO_LONG,), route=sp.GOODS_MOVEMENT_ROUTE))


@then("the posting fails, saying SAP holds two sales orders for {invoice:SapInvoice}, {first:SapDigits} and "
      "{second:SapDigits}")  # fmt: skip
def step_posting_fails_two(context, invoice, first, second):
    _ok(_project(context).posting_failed_saying(sp.TWO_FOUND % (invoice, first, second)))


@then("the posting fails, saying SAP refused the security token for posting the sales orders, after fetching it again")
def step_posting_fails_token(context):
    _ok(_project(context).posting_failed_saying(sp.TOKEN_REFUSED_TWICE % sp.POSTING_WHAT[sp.SALES_ORDER_ROUTE]))


@then("the posting fails, saying SAP Integration Suite refused posting the sales orders, because its allow-list does not "
      "let the call through")  # fmt: skip
def step_posting_fails_cpi(context):
    _ok(_project(context).posting_failed_saying(sp.CPI_REFUSED_POSTING % sp.POSTING_WHAT[sp.SALES_ORDER_ROUTE]))


@then("every call ERP 1 answered for that run went through the write iFlow: the sales order posted after a security "
      "token fetched for it, and the goods movement after its own")  # fmt: skip
def step_posting_calls(context):
    calls = list(reversed(context.erp_api.calls_since(_project(context).posting_started_at)))  # oldest first
    data_calls = [call for call in calls if not context.erp_api.is_sign_in(call)]
    others = [call for call in data_calls if not context.erp_api.through_write(call)]
    assert data_calls and not others, "ERP 1 answered calls not through the write iFlow: %r" % (others or calls)
    for entity_set in (erp.SALES_ORDERS, erp.MATERIAL_DOCUMENTS):
        posts = [at for at, call in enumerate(data_calls) if context.erp_api.is_post_to(call, entity_set)]
        fetches = [at for at, call in enumerate(data_calls) if context.erp_api.is_token_fetch_on(call, entity_set)]
        assert len(posts) == 1 and fetches and fetches[0] < posts[0], (
            "expected one post to %s after a token fetched on it; the calls: %r" % (entity_set, data_calls))  # fmt: skip


# -- the postings: the connection's test, the archive ---------------------------------------------------


@then("the test says OK on the write side, signed in, ERP 1's call log shows SAP's security token fetched for the "
      "sales orders and the goods movements through the write iFlow, and nothing is posted in ERP 1")  # fmt: skip
def step_test_ok_write(context):
    commands = context.connections
    _ok(commands.test_said_ok_with({commands.side_part(sp.WRITE): cc.LINE_OK}))
    calls = [call for call in context.erp_api.calls() if not context.erp_api.is_sign_in(call)]
    for entity_set in (erp.SALES_ORDERS, erp.MATERIAL_DOCUMENTS):
        fetched = [call for call in calls if context.erp_api.is_token_fetch_on(call, entity_set)]
        assert fetched and all(context.erp_api.through_write(call) for call in fetched), (
            "no security token fetched on %s through the write iFlow; the calls: %r" % (entity_set, calls))  # fmt: skip
    posted = context.erp_api.held(api.SALES_ORDERS) + context.erp_api.held(api.MATERIAL_DOCUMENTS)
    assert not posted, "the test posted in ERP 1: %r" % posted


@then("its write entry point lets through the sales orders and the goods movements, to post them and to look them up, "
      "and nothing else")  # fmt: skip
def step_archive_write_calls(context):
    listed = context.sap_allow_lists[sp.WRITE_ALLOW_LIST]
    assert listed == sp.WRITE_CALLS, "the write entry point lets through %r, not %r" % (sorted(listed), sorted(sp.WRITE_CALLS))


@then("the archive's write entry point calls SAP as the write user, and its read entry point as the read user")
def step_archive_users(context):
    users = _project(context).users(context.sap_archive)
    wanted = {sp.WRITE_ENTRY_POINT: sp.WRITE_USER, sp.READ_ENTRY_POINT: sp.READ_USER}
    assert users == wanted, "the entry points call SAP as %r, not %r" % (users, wanted)


# -- the write side signing in with the read side's client (openspec/changes/write-side-read-client) ------------


@given('the write side of "{name:SapText}" has been set with ERP 1\'s addresses only')
def step_write_side_addresses(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).use_write_side(sp.WRITE_ADDRESSES_ONLY)


@given('the write side of "{name:SapText}" has been set with ERP 1\'s addresses only, and has signed in')
def step_write_side_addresses_signed_in(context, name):
    _is(name, sp.CONNECTION, "connection")
    project = _project(context)
    project.use_write_side(sp.WRITE_ADDRESSES_ONLY)
    project.hold_sales(sp.sale(sp.SIGN_IN_SALE, sp.TEST_ORDER_LINES))  # posting it signs the write side in
    project.post_sales()
    _ok(project.posting_problem)
    _ok(context.connection_tokens.holds_good_token(sp.CONNECTION, sp.WRITE))


@given('the write side of "{name:SapText}" has been set with a client of its own ERP 1 accepts')
def step_write_side_own_client(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).use_write_side(sp.WRITE_OWN_CLIENT)


@given('the write side of "{name:SapText}" has been set with ERP 1\'s base address only, and another token address')
def step_write_side_other_token(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).use_write_side(sp.WRITE_OTHER_TOKEN)


@when('the user clears the write side\'s client id and client secret on the connection\'s page, giving the reason '
      '"{reason:SapText}"')  # fmt: skip
def step_clears_write_client(context, reason):
    _project(context).ensure_ready()  # the sides set as the Givens say, before the page is opened
    page = _open_connection_page(context)
    page.clear_field(sp.CONNECTION, cc.ConnectionCommands.side_name(sp.WRITE, sp.CLIENT_ID), reason)
    page.clear_secret(sp.CONNECTION, cc.ConnectionCommands.side_name(sp.WRITE, sp.CLIENT_SECRET), reason)


@when('a run of the flow that reads the products of "{name:SapText}" ends, and then a run of the flow that posts its '
      "sales")  # fmt: skip
def step_products_then_posting(context, name):
    _is(name, sp.CONNECTION, "connection")
    _project(context).run(sp.PRODUCTS)
    _project(context).post_sales()


@when('the operator replaces the read side\'s client secret of "{name:SapText}", giving the reason "{reason:SapText}"')
def step_replaces_read_client_secret(context, name, reason):
    _is(name, sp.CONNECTION, "connection")
    _project(context).replace_read_client_secret(reason)


@then('the connection "{name:SapText}" shows the write side\'s client id and client secret as the read side\'s')
def step_shows_read_client(context, name):
    _is(name, sp.CONNECTION, "connection")
    commands = context.connections
    _ok(commands.shows_side_setting_from_read_side(name, sp.WRITE, sp.CLIENT_ID, erp.CLIENT_ID))
    _ok(commands.shows_side_secret_as(name, sp.WRITE, sp.CLIENT_SECRET, cc.SECRET_OF_READ_SIDE))


@then("the connection's page shows the write side's client id and client secret as the read side's")
def step_page_shows_read_client(context):
    page = _open_connection_page(context)
    _ok(page.shows_from_read_side_problem(cc.ConnectionCommands.side_name(sp.WRITE, sp.CLIENT_ID), erp.CLIENT_ID))
    _ok(page.shows_secret_of_read_side_problem(cc.ConnectionCommands.side_name(sp.WRITE, sp.CLIENT_SECRET)))


@then("the connection's page shows the write side signed in with the same client as the read side")
def step_page_shows_same_client(context):
    _ok(_project(context).posting_problem)
    _ok(_open_connection_page(context).signed_in_same_client_problem(sp.WRITE))


@then("ERP 1 signed the program in twice, and the read side and the write side each hold a token of their own")
def step_two_sign_ins_two_tokens(context):
    given_ = context.given_tokens.token_calls(ERP_SYSTEM)
    assert context.given_tokens.tokens_given(ERP_SYSTEM) == 2, "ERP 1's token calls: %r; %s" % (
        given_, _project(context).posting_problem)  # fmt: skip
    tokens = context.connection_tokens
    for side in (sp.READ, sp.WRITE):
        _ok(tokens.holds_good_token(sp.CONNECTION, side))
    ids = {side: tokens.token_id(sp.CONNECTION, side) for side in (sp.READ, sp.WRITE)}
    assert None not in ids.values() and ids[sp.READ] != ids[sp.WRITE], "the sides' tokens: %r" % ids


@then('the posting fails before any call, saying "{reason:SapText}"')
def step_posting_fails_before_any_call(context, reason):
    project = _project(context)
    _ok(project.posting_failed_saying(reason))
    calls = context.erp_api.calls_since(project.posting_started_at) + project.other_token_address().calls()
    assert not calls, "the posting made a call: %r" % calls


@then('the connection "{name:SapText}" shows the write side\'s client secret as not set, the read side\'s being for '
      "other addresses")  # fmt: skip
def step_shows_secret_elsewhere(context, name):
    _is(name, sp.CONNECTION, "connection")
    _ok(context.connections.shows_side_secret_as(name, sp.WRITE, sp.CLIENT_SECRET, cc.SECRET_FOR_OTHER_ADDRESSES))


@then('the connection "{name:SapText}" shows the write side not signed in yet')
def step_shows_write_not_signed_in(context, name):
    _is(name, sp.CONNECTION, "connection")
    _ok(context.connections.not_signed_in_yet(name, sp.WRITE))
