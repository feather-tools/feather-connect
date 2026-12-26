"""Steps of the sap-s4-cpi-connector capability (openspec/changes/connector-sap-s4-cpi): ERP 1, the
simulated SAP S/4HANA, read by the flow package "shop-flows" through the SAP S4 CPI connector
package and the connection "shop-erp" (pages/sap_project.py); ERP 1 changed, its failure
scenarios switched on and its call log read through its control API (pages/erp_control_api.py).

Testing the connection is a step shared with the connections scenarios (connections_steps.py),
which hands "shop-erp" to the SAP project once the scenario has set its read side; switching on
one of ERP 1's failure scenarios is the ERP 1 simulator's step (erp_steps.py).

Every quoted value is a SapText: text with no quote in it. A sales area ("1000/10") is a
SapSalesArea; an amount ("349.00"), a SapAmount; a product number, a SapProduct; a day ("31
December 2029"), a SapDay; a code of digits kept as text (a barcode, "02"), a SapDigits."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import erp_program as erp
from pages import sap_project as sp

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


register_type(SapText=_text, SapSalesArea=_sales_area, SapAmount=_amount, SapProduct=_product, SapDay=_day,
              SapDigits=_digits, SapVersion=_version)  # fmt: skip


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given_, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given_ == expected, "the suite's %s is %r, not %r" % (what, expected, given_)


def _project(context):
    return context.sap_project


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
    context.sap_allow_lists = project.allow_lists(project.build_iflow())


@then("the archive's read entry point lets through the products, the prices and SAP's account of what each API holds")
def step_archive_read_list(context):
    listed = context.sap_allow_lists[sp.READ_ALLOW_LIST]
    assert listed == sp.READ_CALLS, "the read entry point lets through %r, not %r" % (sorted(listed), sorted(sp.READ_CALLS))


@then("its write entry point lets nothing through")
def step_archive_write_list(context):
    listed = context.sap_allow_lists[sp.WRITE_ALLOW_LIST]
    assert not listed, "the write entry point lets through %r" % sorted(listed)
