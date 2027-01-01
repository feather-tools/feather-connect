"""Steps of the templates' capabilities: the two example templates (openspec/changes/light-simulator),
erp-materials-to-pos-template and pos-sales-posting-template, and the three generic ones
(openspec/changes/generic-templates), table-to-warehouse-template, api-to-warehouse-template and
webhook-to-api-template, and currency-rates-template (openspec/changes/currency-rates-example). A project started from a template, its example settings pointed at the
scenario's simulator, shop database and DuckDB file, its flows run or a signed webhook sent, and what
reached POS 1, ERP 1, the shop's tables, the report, the warehouse and the price check
(pages/template_project.py).

Starting a project from a template and 'the developer runs the flow "..."' are steps of the
project-commands scenarios (project_commands_steps.py), which hand a template's flow to the same
page object. "The user" rings up a bill on POS 1's card of the control page
(pages/pos_control_page.py) and changes a price, or renames a material, on ERP 1's
(pages/simulator_control_page.py).
"""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

ERP_TEMPLATE, POS_TEMPLATE, WEBHOOK_TEMPLATE = "erp-materials-to-pos", "pos-sales-posting", "webhook-to-api"
FEED_FOLDER, SALES_FOLDER = "shop-feed", "shop-sales"  # the folders the scenarios' words name
STARTING_BILLS = 5  # POS 1's starting set: B-0001 to B-0005


@parse.with_pattern(r"\d+\.\d{2}")
def _money(text):
    """An amount in rupees, as the words give it: "135.00"."""
    return Decimal(text)


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d{4}-\d{2}-\d{2}")
def _day(text):
    """A day, as the words give it: "2026-12-30"."""
    return text


register_type(TMoney=_money, TText=_text, TDay=_day)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _template(context):
    return context.template_project


def _ring_up(context, bill, quantity, material, price):
    """The user rings up the bill on POS 1's card of the control page, one line."""
    context.simulator.start()
    context.pos_page.add_bill(bill, [(quantity, material, "%.2f" % price)])


def _give_rates(context, rates):
    """The rates service gives each day's rupees for a dollar from now on."""
    for day, rupees in rates.items():
        _template(context).rates_api.give(day, rupees)


def _holds_rates(context, rates):
    """Fails unless the database holds each day's rupees for a dollar."""
    held = _template(context).rupee_rates()
    assert rates.items() <= held.items(), "the database's rupee rates are %r" % held


# -- Given -----------------------------------------------------------------


@given("the project keeps the example settings it came with, pointing at ERP 1, POS 1 and the shop's database, whose "
       "tables it has made")  # fmt: skip
def step_example_settings_feed(context):
    _template(context).keep_example_settings()


@given("the project keeps the example settings it came with, pointing at POS 1, ERP 1, the shop's database and a sales "
       "report file, whose tables it has made")  # fmt: skip
def step_example_settings_sales(context):
    _template(context).keep_example_settings()


@given("the project keeps the example settings it came with, pointing at the shop's database, whose sample orders it "
       "has made, and at the warehouse it has made")  # fmt: skip
def step_example_settings_table(context):
    _template(context).keep_example_settings()


@given("the project keeps the example settings it came with, pointing at ERP 1 and at the warehouse it has made")
def step_example_settings_api(context):
    _template(context).keep_example_settings()


@given("the project runs on the hub, with the example settings it came with, pointing at ERP 1 and POS 1, and its "
       "webhook's secret set")  # fmt: skip
def step_webhook_on_hub(context):
    _template(context).webhook_on_hub(WEBHOOK_TEMPLATE)


@given('the user has renamed "{material:TText}" to "{name:TText}" in ERP 1')
def step_user_renamed(context, material, name):
    context.simulator_page.rename_material(material, name)


@given('the developer has run the flow "{flow:TText}" of a project started from the template "{template:TText}"')
def step_has_run_on_hub(context, flow, template):
    project = _template(context)
    project.ensure_started(template, FEED_FOLDER if template == ERP_TEMPLATE else SALES_FOLDER)
    project.run(flow)


@given('the user has then changed the price of "{material:TText}" to {amount:TMoney} in ERP 1')
def step_user_changed_price(context, material, amount):
    context.simulator_page.change_price(material, "%.2f" % amount)


@given('a project started from the template "{template:TText}", keeping its example settings')
def step_project_on_hub(context, template):
    project = _template(context)
    project.ensure_started(template, FEED_FOLDER if template == ERP_TEMPLATE else SALES_FOLDER)
    project.keep_example_settings(template)


@given('the user has rung up the bill "{bill:TText}" in POS 1, {quantity:d} "{material:TText}" at {price:TMoney} rupees')
def step_rung_up(context, bill, quantity, material, price):
    _ring_up(context, bill, quantity, material, price)


@given('the user has rung up the bill "{bill:TText}" in POS 1, {quantity:d} "{material:TText}" at {price:TMoney} rupees, '
       "for {total:TMoney} rupees")  # fmt: skip
def step_rung_up_total(context, bill, quantity, material, price, total):
    assert quantity * price == total, "%d at %s is not %s" % (quantity, price, total)
    _ring_up(context, bill, quantity, material, price)


@given('the shop\'s database holds the ERP\'s prices, "{material:TText}" at {amount:TMoney} rupees, from a project started '
       'from the template "{template:TText}"')  # fmt: skip
def step_shop_holds_erp_prices(context, material, amount, template):
    project = _template(context)
    project.ensure_started(template, FEED_FOLDER)
    project.run("prices-feed")
    held = project.shop_prices()
    assert held.get(material) == amount, "the shop's prices are %r" % held


@given('the {count:d} starting bills and the bill "{bill:TText}", {quantity:d} "{material:TText}" at {price:TMoney} rupees, '
       'have reached the shop\'s database through a project started from the template "{template:TText}"')  # fmt: skip
def step_bills_reached_shop(context, count, bill, quantity, material, price, template):  # noqa: PLR0913 - the words' parts
    project = _template(context)
    _ring_up(context, bill, quantity, material, price)
    project.ensure_started(template, SALES_FOLDER)
    project.run("sales-posting")
    held = project.shop_bills()
    assert len(held) == count + 1 and bill in held, "the shop's bills are %r" % held


@given("the project is pointed at a rates service and at a database whose table it has made")
def step_rates_settings(context):
    _template(context).keep_example_settings()


@given("the rates service gives the dollar at {first:TMoney} rupees for {first_day:TDay} and at {second:TMoney} for "
       "{second_day:TDay}")  # fmt: skip
def step_rates_given(context, first, first_day, second, second_day):
    _give_rates(context, {first_day: first, second_day: second})


@given('the developer has run the flow "{flow:TText}", and the database holds the dollar at {first:TMoney} rupees for '
       "{first_day:TDay} and at {second:TMoney} for {second_day:TDay}")  # fmt: skip
def step_rates_run_before(context, flow, first, first_day, second, second_day):  # noqa: PLR0913 - the words' parts
    _template(context).started("currency-rates", "my-rates")
    _give_rates(context, {first_day: first, second_day: second})
    _template(context).run_rates(flow)
    _holds_rates(context, {first_day: first, second_day: second})


@given("the rates service has since corrected {day:TDay} to {corrected:TMoney} rupees, and gives {new:TMoney} for "
       "{new_day:TDay}")  # fmt: skip
def step_rates_corrected(context, day, corrected, new, new_day):
    _give_rates(context, {day: corrected, new_day: new})


# -- When ------------------------------------------------------------------


@when('the developer runs the flows "{first:TText}" and "{second:TText}"')
def step_run_flows(context, first, second):
    _template(context).run(first, second)


@when('the developer runs the flow "{flow:TText}" again')
def step_run_again(context, flow):
    project = _template(context)
    if "currency-rates" in project.copies:
        project.run_rates(flow)
        return
    project.mark_pos_calls()  # what this run sends POS 1 is counted from here
    project.run(flow)


@when('a webhook signed with the secret names "{material:TText}"')
def step_webhook_names(context, material):
    _template(context).send_webhook(material, WEBHOOK_TEMPLATE)


@when("an approver approves the hold")
def step_approve_hold(context):
    _template(context).approve_hold()


@when("the developer runs the price check")
def step_price_check(context):
    _template(context).run_price_check()


# -- Then: POS 1 and ERP 1 ---------------------------------------------------


@then('POS 1 was sent {count:d} items, among them "{material:TText}" "{name:TText}" at {amount:TMoney} rupees')
def step_pos_sent_items(context, count, material, name, amount):
    items = context.pos_api.items_sent()
    assert len(items) == count and (material, name) in items, "POS 1 was sent the items %r" % items
    prices = context.pos_api.prices_sent_for(material)
    assert prices == [amount], "POS 1 was sent the prices %r for %s" % (prices, material)


@then('POS 1 was sent the item "{material:TText}" "{name:TText}"')
def step_pos_sent_item(context, material, name):
    _ok(_template(context).within(context.pos_api.items_sent, lambda items: None if (material, name) in items
                                  else "POS 1 was sent the items %r" % items))  # fmt: skip


@then('POS 1 was sent the price {amount:TMoney} rupees for "{material:TText}", and no other price again')
def step_pos_sent_one_price(context, amount, material):
    prices = context.pos_api.prices_sent_for(material)
    assert prices == [amount], "POS 1 holds the prices %r for %s" % (prices, material)
    put = _template(context).prices_put_since_mark()
    assert put == [material], "the second run put these prices to POS 1: %r" % put


@then('ERP 1 was sent the sale of bill "{bill:TText}", for {total:TMoney} rupees')
def step_erp_sent_sale(context, bill, total):
    _ok(_template(context).within(lambda: context.erp_api.sales_sent(bill),
                                  lambda sent: None if sent == [total] else "ERP 1 was sent %r of %s" % (sent, bill)))


@then('ERP 1 was sent no sale of bill "{bill:TText}", and a hold waits with it')
def step_erp_sent_no_sale_held(context, bill):
    project = _template(context)
    _ok(project.hold_waits_with(bill))
    sent = context.erp_api.sales_sent(bill)
    assert sent == [], "ERP 1 was sent %r of %s" % (sent, bill)


# -- Then: the warehouse -------------------------------------------------------------


@then("the warehouse holds {count:d} orders, order {order:d} of {total:TMoney} among them")
def step_warehouse_orders(context, count, order, total):
    held = _template(context).warehouse_rows("orders", "order_id")
    assert len(held) == count and str(order) in held and held[str(order)]["total"] == total, (
        "the warehouse's orders are %r" % held)  # fmt: skip


@then('the warehouse holds {count:d} materials, "{material:TText}" "{name:TText}" among them')
def step_warehouse_materials(context, count, material, name):
    held = _template(context).warehouse_rows("materials", "material")
    assert len(held) == count and held.get(material, {}).get("name") == name, "the warehouse's materials are %r" % held


# -- Then: the shop's database, the report, the price check ---------------------------


@then('the shop\'s database holds {count:d} materials, "{material:TText}" "{name:TText}" at {amount:TMoney} rupees among them')
def step_shop_materials(context, count, material, name, amount):
    held = _template(context).material_prices()
    assert len(held) == count and held.get(material) == (name, amount), "the shop's materials are %r" % held


@then('the shop\'s database holds "{material:TText}" at {amount:TMoney} rupees')
def step_shop_price(context, material, amount):
    held = _template(context).shop_prices()
    assert held.get(material) == amount, "the shop's prices are %r" % held


@then('the shop\'s database holds the bill "{bill:TText}" and its one line')
def step_shop_bill_one_line(context, bill):
    held = _template(context).shop_bills()
    assert held.get(bill) == 1, "the shop's bills, each with its lines' count, are %r" % held


@then('the shop\'s database already holds the bill "{bill:TText}"')
def step_shop_bill_already(context, bill):
    project = _template(context)
    _ok(project.within(project.shop_bills, lambda held: None if bill in held else "the shop's bills are %r" % held))


@then('the sales report shows "{material:TText}" sold {quantity:d} for {amount:TMoney} rupees, with bill "{other:TText}"\'s '
      "{others:d} the only others")  # fmt: skip
def step_report_sold(context, material, quantity, amount, other, others):  # noqa: PLR0913 - the words' parts
    sold, by_bill = _template(context).report_sold(material)
    assert sold == (quantity, amount), "the report shows %s sold %r (quantity, amount)" % (material, sold)
    besides = {key: value for key, value in by_bill.items() if key != other}
    assert by_bill.get(other) == others and sum(besides.values()) == quantity - others, (
        "the report's bills sold %s as %r" % (material, by_bill))  # fmt: skip


@then('it lists the bill "{bill:TText}"\'s line of "{material:TText}" at {price:TMoney} rupees, against the ERP\'s '
      "{erp_price:TMoney}")  # fmt: skip
def step_price_check_lists(context, bill, material, price, erp_price):
    lines = _template(context).price_check_lines()
    assert (bill, material, price, erp_price) in lines, "the price check lists %r" % lines


@then('it lists no line of the bill "{bill:TText}"')
def step_price_check_not_lists(context, bill):
    lines = _template(context).price_check_lines()
    assert all(line[0] != bill for line in lines), "the price check lists %r" % lines


# -- Then: the currency rates ------------------------------------------------------


@then("the database holds the dollar at {first:TMoney} rupees for {first_day:TDay} and at {second:TMoney} for "
      "{second_day:TDay}")  # fmt: skip
def step_database_rates(context, first, first_day, second, second_day):
    _holds_rates(context, {first_day: first, second_day: second})


@then("that run wrote {count:d} rates")
def step_rates_written(context, count):
    written = _template(context).rates_written()
    assert written == count, "the run wrote %d rates" % written


@then("that run asked only for the rates since {day:TDay}")
def step_rates_asked_since(context, day):
    asked = _template(context).rates_api.asked_from
    assert asked[-1] == day, "the runs asked for the rates since %r" % asked
