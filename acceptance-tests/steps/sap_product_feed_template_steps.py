"""Steps of the sap-product-feed-template capability (openspec/changes/template-sap-product-feed): a
project started from the template "sap-product-feed", its example settings pointed at ERP 1 and the
shop's database, its flows run, and what reached the shop's tables (pages/template_project.py).

Starting the project, running one flow and adding a customer's price in ERP 1 are steps shared with
the project-commands scenarios (project_commands_steps.py) and the SAP S4 CPI connector's
(sap_connector_steps.py), whose value types (SapProduct, SapAmount, SapSalesArea, SapDay, SapDigits,
SapText) these steps use: this file loads after that one."""

from decimal import Decimal

from behave import given, then, when

from pages import template_project as tp

def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _template(context):
    return context.template_project


@given("the project keeps the example settings it came with, pointing at ERP 1 and the shop's database, whose tables "
       "it has made")  # fmt: skip
def step_example_settings(context):
    _template(context).keep_example_settings()


@when('the developer runs the flows "{first:SapText}" and "{second:SapText}"')
def step_run_flows(context, first, second):
    _template(context).run(first, second)


@then('the shop\'s products hold {count:d} products, {product:SapProduct} "{name:SapText}" with the barcode '
      "{barcode:SapDigits}")  # fmt: skip
def step_shop_products(context, count, product, name, barcode):
    project = _template(context)
    _ok(project.runs_failed())
    held = project.products()
    assert len(held) == count, "the shop's products hold %d: %r" % (len(held), sorted(held))
    row = held.get(product) or {}
    assert (row.get(tp.NAME), row.get(tp.BARCODE)) == (name, barcode), "%s is %r" % (product, row)


@then("the shop's prices hold {product:SapProduct}'s prices: {first:SapAmount} rupees in {area:SapSalesArea} until "
      "{first_end:SapDay}, {second:SapAmount} rupees from {second_start:SapDay}, and {third:SapAmount} rupees in "
      "{other:SapSalesArea}")  # fmt: skip
def step_shop_prices(context, product, first, area, first_end, second, second_start, third, other):  # noqa: PLR0913 - the words' parts
    project = _template(context)
    _ok(project.runs_failed())
    held = project.prices_of(product)
    found = sorted((sales_area, amount, currency) for sales_area, amount, _start, _end, currency in held)
    wanted = sorted([(area, Decimal(first), tp.RUPEES), (area, Decimal(second), tp.RUPEES),
                     (other, Decimal(third), tp.RUPEES)])  # fmt: skip
    assert found == wanted, "the shop's prices of %s are %r" % (product, held)
    by_amount = {amount: (start, end) for sales_area, amount, start, end, _currency in held if sales_area == area}
    assert by_amount[Decimal(first)][1] == first_end, "the price of %s ends %s" % (first, by_amount[Decimal(first)][1])
    assert by_amount[Decimal(second)][0] == second_start, "the price of %s starts %s" % (second, by_amount[Decimal(second)][0])


@then("the shop's prices hold {product:SapProduct}'s general price of {price:SapAmount} rupees in {area:SapSalesArea} "
      "from {start:SapDay}")  # fmt: skip
def step_shop_general_price(context, product, price, area, start):
    project = _template(context)
    _ok(project.runs_failed())
    held = project.prices_of(product)
    from_then = [amount for sales_area, amount, valid_from, _end, _currency in held
                 if sales_area == area and valid_from == start]  # fmt: skip
    assert from_then == [Decimal(price)], "the shop's prices of %s are %r" % (product, held)


@then("the shop's prices hold no price of {price:SapAmount} rupees")
def step_shop_no_price(context, price):
    amounts = _template(context).amounts()
    assert Decimal(price) not in amounts, "the shop's prices hold %s among %r" % (price, sorted(amounts))
