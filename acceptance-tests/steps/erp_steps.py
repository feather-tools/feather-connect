"""Steps of the erp-simulator capability (openspec/changes/light-simulator): the light ERP 1, a
plug-in of the simulator app, with its materials, their prices and the sales it is sent.

"A program" calls ERP 1 at its own address, as a connector would (pages/erp_program.py); "a
test" reads what ERP 1 was sent through the control API (pages/erp_control_api.py); "the user"
is a person on the control page, at ERP 1's card (pages/simulator_control_page.py). The
simulator is started for each scenario (support/simulator.py) with ERP 1 alone.
"""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.erp_program import MATERIALS, NOT_FOUND, OK, UNAUTHORIZED, UNPROCESSABLE, sale_line

SALE_LINE = r'\d+ "[^"]+" at \d+\.\d{2} rupees'  # one line of a sale in words: 2 "TEA-001" at 120.00 rupees


@parse.with_pattern(r"\d+\.\d{2}")
def _amount(text):
    """An amount in rupees, as the words give it: "135.00"."""
    return Decimal(text)


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"materials|prices")
def _kind(text):
    """A kind of record ERP 1 serves."""
    return text


@parse.with_pattern(r"%s(?: and %s)*" % (SALE_LINE, SALE_LINE))
def _sale_lines(text):
    """The lines of a sale the words name, each as (quantity, material, price "120.00")."""
    found = parse.findall('{quantity:d} "{material}" at {price} rupees', text)
    return [(one["quantity"], one["material"], one["price"]) for one in found]


register_type(ErpAmount=_amount, ErpText=_text, ErpKind=_kind, SaleLines=_sale_lines)


def _start(context):
    """The scenario's simulator, started with ERP 1 alone."""
    context.erp_api.start()


def _program(context):
    return context.erp_program


def _signed_in(context):
    """The simulator started and the program signed in."""
    _start(context)
    _program(context).sign_in()
    return _program(context)


def _lines(lines):
    """A sale's lines as a program posts them, numbered from 1."""
    return [sale_line(number, quantity, material, price) for number, (quantity, material, price) in
            enumerate(lines, start=1)]  # fmt: skip


# -- the simulator, and a program signed in --------------------------------------------------


@given("the simulator is running with ERP 1")
def step_simulator_running_with_erp_1(context):
    _start(context)


@given("a program has signed in to ERP 1")
def step_program_has_signed_in(context):
    _signed_in(context)


@given("a program has signed in to ERP 1 and has noted the time")
def step_program_signed_in_noted_time(context):
    _signed_in(context).note_time()


# -- the user, on the control page -------------------------------------------------------------


@given('the user has then changed the price of "{material:ErpText}" to {amount:ErpAmount} on the control page')
def step_user_has_changed_price(context, material, amount):
    context.simulator_page.change_price(material, "%.2f" % amount)


@given('the user has deleted the material "{material:ErpText}" on the control page')
def step_user_has_deleted_material(context, material):
    context.simulator_page.delete_material(material)


# -- a program's reads -------------------------------------------------------------------------


@when("a program reads the materials of ERP 1 without signing in")
def step_reads_without_signing_in(context):
    _program(context).forget_sign_in()
    _program(context).read(MATERIALS)


@when("a program signs in with its client details and reads the materials of ERP 1")
def step_signs_in_and_reads(context):
    _program(context).sign_in()
    _program(context).read(MATERIALS)


@when("the program reads the {kind:ErpKind} changed since the noted time")
def step_reads_changed_since(context, kind):
    _program(context).read_changed_since_noted(kind)


@when("the program reads the {kind:ErpKind} {per_page:d} to a page")
def step_reads_pages(context, kind, per_page):
    _program(context).read(kind, per_page=per_page)


@when('the program reads the material "{material:ErpText}" alone')
def step_reads_material_alone(context, material):
    _program(context).read_one(MATERIALS, material)


@then('it is told it must sign in, and does not get "{material:ErpText}"')
def step_told_to_sign_in(context, material):
    read = _program(context).last
    assert read.status == UNAUTHORIZED and read.last.error(), (
        "expected to be told to sign in (401, with what is wrong), the program got %r" % read
    )
    assert material not in read.materials(), "the program got %s without signing in: %r" % (material, read)


@then('it gets {count:d} materials, among them "{material:ErpText}" "{name:ErpText}"')
def step_gets_materials(context, count, material, name):
    read = _program(context).last
    assert read.answered(), "the materials could not be read: %r" % read
    assert len(read.records()) == count, "expected %d materials, the program got %r" % (count, read.materials())
    assert read.names_of(material) == [name], "expected %s named %r, the program got %r" % (material, name, read)


@then('it gets "{material:ErpText}" at {amount:ErpAmount} rupees alone')
def step_gets_price_alone(context, material, amount):
    read = _program(context).last
    assert read.answered(), "the prices could not be read: %r" % read
    assert read.prices() == [(material, amount)], "expected only %s at %s, the program got %r" % (
        material, amount, read.prices())  # fmt: skip


@then("it gets {pages:d} pages of {sizes} prices, the last saying no more follow")
def step_gets_pages_of_prices(context, pages, sizes):
    read = _program(context).last
    expected = [int(size) for size in sizes.replace(" and ", ", ").split(", ")]
    assert read.answered(), "the prices could not be read: %r" % read
    assert len(expected) == pages and read.page_sizes() == expected, "expected pages of %s, the program got %r" % (
        expected, read.page_sizes())  # fmt: skip
    assert not read.more_follow(), "the last page said more follow: %r" % read.last


@then('among them "{material:ErpText}" at {amount:ErpAmount} rupees')
def step_among_them_price(context, material, amount):
    read = _program(context).last
    assert read.amounts_of(material) == [amount], "expected %s at %s once, the program got %r" % (
        material, amount, read.prices())  # fmt: skip


@then('it is told "{material:ErpText}" is not there')
def step_told_not_there(context, material):
    answer = _program(context).last
    assert answer.status == NOT_FOUND and answer.error(), (
        "expected to be told %s is not there (404, with what is wrong), the program got %r" % (material, answer)
    )


# -- sales posted ------------------------------------------------------------------------------


@when('the program posts the sale of bill "{bill:ErpText}", {lines:SaleLines}, twice')
def step_posts_sale_twice(context, bill, lines):
    for _time in range(2):
        answer = _program(context).post_sale(bill, _lines(lines))
        assert answer.status == OK, "ERP 1 did not take the sale of %s: %r" % (bill, answer)


@when('the program posts the sale of bill "{bill:ErpText}", {lines:SaleLines}')
def step_posts_sale(context, bill, lines):
    _program(context).post_sale(bill, _lines(lines))


@then('ERP 1 was sent one sale of bill "{bill:ErpText}", for {total:ErpAmount} rupees')
def step_sent_one_sale(context, bill, total):
    sent = context.erp_api.sales_sent(bill)
    assert sent == [total], "expected one sale of %s for %s, ERP 1 was sent %r" % (bill, total, sent)


@then('it is refused, the program told ERP 1 holds no material "{material:ErpText}"')
def step_sale_refused(context, material):
    answer = _program(context).last
    said = answer.error() or ""
    assert answer.status == UNPROCESSABLE and material in said and "no material" in said, (
        "expected the sale refused (422) for holding no material %s, the program got %r" % (material, answer)
    )


@then('ERP 1 was sent no sale of bill "{bill:ErpText}"')
def step_sent_no_sale(context, bill):
    sent = context.erp_api.sales_sent(bill)
    assert not sent, "ERP 1 was sent a sale of %s: %r" % (bill, sent)

