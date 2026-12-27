"""Tests of `fcon check`: every finding about the project's files and declarations, offline (design decision 5)."""

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from fcon_cli.project.layout import Project, declarations
from fcon_sdk import write_catalog

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

FLOW_MODULE = "src/shop_flows/orders_sync.py"

# A flows module with a destination that has settings, and two flows whose routes a test may give a parent.
_FLOWS = '''"""Flows of the test."""
from typing import Literal

import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination


class CrmSettings(fc.Settings):
    batch_size: int = 500
    region: Literal["eu", "in"] = "in"
    token: fc.Secret = fc.Secret("crm_token")


class Crm(MemoryDestination):
    settings = CrmSettings


class NeedsValue(fc.Settings):
    endpoint: str


class Api(MemoryDestination):
    settings = NeedsValue


class Skipping(MemoryDestination):
    deletes = "%(deletes)s"


customers = fc.Dataset("customers", source=FetchingMemorySource(key="id"), key="id", change=fc.Full()%(customers)s)
orders = fc.Dataset("orders", source=FetchingMemorySource(key="id"), key="id", change=fc.Full())
customers_flow = fc.Flow("customers-sync", customers, to=[Crm("crm-customers"), Api("api"), Skipping("archive")])
orders_flow = fc.Flow("orders-sync", orders, to=[fc.Route(Crm("crm-orders")%(parent)s)])
%(more)s'''


def _flows(project: Path, deletes: str = "apply", customers: str = "", parent: str = "", more: str = "") -> None:
    """Writes the test's flows module over the generated one."""
    text = _FLOWS % {"deletes": deletes, "customers": customers, "parent": parent, "more": more}
    (project / FLOW_MODULE).write_text(text, encoding="utf-8")


def _codes(fcon: Fcon) -> list[tuple[str, str]]:
    """The check's findings, as (level, code), with its exit code checked against them."""
    code, output = fcon("check", "--json")
    answer = json.loads(output)
    assert code == answer["exit_code"]
    return [(each["level"], each["code"]) for each in answer["findings"]]


def _settings(project: Path, text: str) -> None:
    """Adds `text` to the project's fcon.toml."""
    with (project / "fcon.toml").open("a", encoding="utf-8") as file:
        file.write("\n" + text + "\n")


def test_a_new_project_passes_with_no_finding(project: Path, fcon: Fcon) -> None:
    code, output = fcon("check")
    assert code == 0
    assert output.splitlines() == ["checked shop-flows 0.1.0: the flow orders-sync.", "the check passes."]


def test_the_check_names_its_flows_in_words(project: Path, fcon: Fcon) -> None:
    _flows(project)
    code, output = fcon("check")
    assert "the flows customers-sync and orders-sync." in output
    (project / FLOW_MODULE).write_text('"""No flow yet."""\n', encoding="utf-8")
    code, output = fcon("check")
    assert code == 0 and "checked shop-flows 0.1.0: no flow." in output


def test_outside_a_project_the_command_is_used_wrongly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon
) -> None:
    monkeypatch.chdir(tmp_path)
    code, output = fcon("check")
    assert code == 2 and "there is no Feather Connect project here" in output and "fcon new flow" in output


def test_the_project_is_found_from_a_folder_below_it(
    project: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon
) -> None:
    monkeypatch.chdir(project / "tests")
    assert fcon("check")[0] == 0


def test_a_settings_file_that_is_not_toml_is_an_error(project: Path, fcon: Fcon) -> None:
    (project / "fcon.local.toml").write_text("batch_size = \n", encoding="utf-8")
    (project / ".gitignore").write_text("fcon.local.toml\n", encoding="utf-8")
    assert _codes(fcon) == [("error", "bad-toml")]


def test_files_saved_with_a_byte_order_mark_are_read(project: Path, fcon: Fcon) -> None:
    for name in ("fcon.toml", "pyproject.toml"):  # PowerShell 5.1's Set-Content -Encoding utf8 writes one
        (project / name).write_text((project / name).read_text(encoding="utf-8"), encoding="utf-8-sig")
    (project / "fcon.local.toml").write_text("[secrets]\n", encoding="utf-8-sig")
    (project / ".gitignore").write_text("fcon.local.toml\n", encoding="utf-8")
    assert _codes(fcon) == []


def test_a_pyproject_without_name_or_version_is_an_error(project: Path, fcon: Fcon) -> None:
    (project / "pyproject.toml").write_text('[project]\nname = "shop-flows"\n', encoding="utf-8")
    assert _codes(fcon) == [("error", "bad-pyproject")]


def test_a_package_name_the_catalog_cannot_take_is_an_error(project: Path, fcon: Fcon) -> None:
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace('"shop-flows"', '"shop_flows"'), encoding="utf-8"
    )
    assert ("error", "bad-package-name") in _codes(fcon)


@pytest.mark.parametrize(("contract", "finding"), [("", "contract-missing"), ('"one"', "contract-missing"),
                                                    ("true", "contract-missing"), ("2", "contract-not-supported")])  # fmt: skip
def test_the_contract_must_be_one_this_library_supports(project: Path, fcon: Fcon, contract: str, finding: str) -> None:
    text = (project / "fcon.toml").read_text(encoding="utf-8")
    (project / "fcon.toml").write_text(
        text.replace("contract = 1", f"contract = {contract}" if contract else ""), encoding="utf-8"
    )
    assert _codes(fcon) == [("error", finding)]


def test_a_secrets_table_in_the_project_file_is_an_error_without_its_value(project: Path, fcon: Fcon) -> None:
    _settings(project, '[secrets]\ncrm_token = "s3cret-value"')
    code, output = fcon("check")
    assert code == 1 and "holds the value of the secret crm_token" in output and "fcon.local.toml" in output
    assert "s3cret-value" not in output
    assert _codes(fcon) == [("error", "literal-secret")]


def test_an_address_with_a_password_in_the_project_file_is_an_error(project: Path, fcon: Fcon) -> None:
    _settings(project, '[connections.shop]\naddress = "postgresql://shop:hunter2@db/shop"\nother = "https://db/shop"')
    _, output = fcon("check")
    assert "connections.shop.address in fcon.toml" in output and "hunter2" not in output
    assert _codes(fcon) == [("error", "literal-secret")]


def test_a_local_file_git_does_not_ignore_is_a_warning(project: Path, fcon: Fcon) -> None:
    (project / "fcon.local.toml").write_text("", encoding="utf-8")
    assert _codes(fcon) == []
    (project / ".gitignore").write_text("dist/\n", encoding="utf-8")
    assert _codes(fcon) == [("warning", "local-file-not-ignored")]
    (project / ".gitignore").unlink()
    assert _codes(fcon) == [("warning", "local-file-not-ignored")]


def test_a_module_that_cannot_be_imported_is_named_and_the_file_checks_still_run(project: Path, fcon: Fcon) -> None:
    flow = project / FLOW_MODULE
    flow.write_text("import shop_api_client\n" + flow.read_text(encoding="utf-8"), encoding="utf-8")
    _settings(project, '[secrets]\ncrm_token = "x"')
    assert _codes(fcon) == [("error", "literal-secret"), ("error", "import-failed")]


def test_settings_are_checked_against_each_connectors_declared_settings(project: Path, fcon: Fcon) -> None:
    _flows(project)
    _settings(project, '[settings.api]\nendpoint = "https://api"\n[settings.crm-orders]\nbatch_size = "many"')
    assert _codes(fcon) == [("error", "setting-wrong-type")]


def test_a_setting_with_no_value_anywhere_is_a_warning(project: Path, fcon: Fcon) -> None:
    _flows(project)
    code, output = fcon("check")
    assert code == 0 and "endpoint has no value" in output
    assert _codes(fcon) == [("warning", "setting-without-value")]


def test_a_value_for_a_secret_field_is_an_error(project: Path, fcon: Fcon) -> None:
    _flows(project)
    _settings(project, '[settings.api]\nendpoint = "e"\n[settings.crm-customers]\ntoken = "s3cret"')
    assert _codes(fcon) == [("error", "secret-set-as-setting")]


def test_settings_for_a_name_the_package_lacks_or_a_connector_without_settings(project: Path, fcon: Fcon) -> None:
    _settings(project, "[settings.returns]\nbatch_size = 1\n[settings.orders-sync-destination]\nbatch_size = 1")
    assert _codes(fcon) == [("error", "settings-for-unknown-name"), ("error", "connector-without-settings")]


def test_one_name_for_two_kinds_is_an_error(project: Path, fcon: Fcon) -> None:
    text = (project / FLOW_MODULE).read_text(encoding="utf-8").replace('"orders-sync-records"', '"orders-sync"')
    (project / FLOW_MODULE).write_text(text, encoding="utf-8")
    assert _codes(fcon) == [("error", "name-used-twice")]


def test_a_parent_route_the_parent_dataset_is_not_sent_to_is_an_error(project: Path, fcon: Fcon) -> None:
    _flows(project, parent=', parent=fc.ParentRoute(customers, "crm", "customer_id")')
    _, output = fcon("check")
    assert "Name one of its routes: crm-customers, api, archive." in output
    assert ("error", "no-such-parent-route") in _codes(fcon)


def test_a_parent_dataset_no_flow_sends_is_an_error(project: Path, fcon: Fcon) -> None:
    _flows(
        project,
        parent=', parent=fc.ParentRoute(fc.Dataset("people", source=FetchingMemorySource(key="id"), key="id", change=fc.Full()), "crm", "id")',
    )
    _, output = fcon("check")
    assert "Send people to the parent's destination in a flow of the package." in output


def test_parents_in_a_cycle_are_an_error(project: Path, fcon: Fcon) -> None:
    more = (
        'loop = fc.Dataset("loop", source=FetchingMemorySource(key="id"), key="id", change=fc.Full())\n'
        'route = fc.Route(MemoryDestination("loop-out"))\n'
        'route.parent = fc.ParentRoute(loop, "loop-out", "id")\n'
        'loop_flow = fc.Flow("loop-sync", loop, to=[route])\n'
    )
    _flows(project, parent=', parent=fc.ParentRoute(customers, "crm-customers", "customer_id")', more=more)
    assert ("error", "parent-cycle") in _codes(fcon)


def test_personal_fields_must_be_in_the_shape_and_name_a_person(project: Path, fcon: Fcon) -> None:
    _flows(project, customers=', shape={"id": int, "email": str}, personal=("email", "phone"), person_key="person"')
    findings = _codes(fcon)
    assert findings.count(("error", "personal-not-in-shape")) == 2
    _flows(project, customers=', personal=("email",)')
    assert ("warning", "personal-without-person-key") in _codes(fcon)


def test_a_source_that_says_what_it_does_with_deletes_is_warned_of_in_its_own_words(project: Path, fcon: Fcon) -> None:
    text = (project / FLOW_MODULE).read_text(encoding="utf-8").replace("fc.Full()", 'fc.Cursor("updated_at")')
    note = 'fc.CheckNote("missing-records-kept", "records missing from the list are never deleted", "Give one=.")'
    text += f"records.first_source.deletes_note = {note}\n"
    (project / FLOW_MODULE).write_text(text, encoding="utf-8")

    _, output = fcon("check")

    assert "records missing from the list are never deleted" in output
    assert _codes(fcon) == [("warning", "missing-records-kept")]


_KEEPS_MISSING = """
from fcon_sdk.testing import MemorySource


class Shop(MemorySource):
    deletes_note = fc.CheckNote("missing-records-kept", "a record missing is kept", "Give one=.")
"""


def test_a_full_read_of_a_source_that_keeps_missing_records_is_refused(project: Path, fcon: Fcon) -> None:
    more = _KEEPS_MISSING + (
        'sales = fc.Dataset("sales", source=Shop(key="id"), key="id", change=fc.Full())\n'
        'sales_flow = fc.Flow("sales-in", sales, to=[MemoryDestination("sales-copy")])\n'
    )
    _flows(project, more=more)

    status, output = fcon("check")

    assert ("error", "full-deletes-unasked") in _codes(fcon)
    assert status == 1
    assert (
        "the dataset sales is read with Full(), which deletes a record the read leaves out without asking the source, "
        "and its source says that a missing record is not a deleted one" in output
    )


def test_a_full_read_of_a_tables_row_that_keeps_missing_records_is_refused(project: Path, fcon: Fcon) -> None:
    more = _KEEPS_MISSING + (
        'shops = fc.Slices("shop", [fc.Slice("north", source=MemorySource(key="id")), '
        'fc.Slice("south", source=Shop(key="id"))])\n'
        'sales = fc.Dataset("sales", source=shops, key="id", change=fc.Full())\n'
        'sales_flow = fc.Flow("sales-in", sales, to=[MemoryDestination("sales-copy")])\n'
    )
    _flows(project, more=more)

    assert ("error", "full-deletes-unasked") in _codes(fcon)


def test_two_flows_sending_one_dataset_and_change_stamps_are_warnings(project: Path, fcon: Fcon) -> None:
    text = (project / FLOW_MODULE).read_text(encoding="utf-8").replace("fc.Full()", 'fc.Cursor("updated_at")')
    text += 'again = fc.Flow("orders-again", records, to=[MemoryDestination("again")])\n'
    (project / FLOW_MODULE).write_text(text, encoding="utf-8")
    assert _codes(fcon) == [("warning", "dataset-shared"), ("warning", "cursor-misses-deletes")]


_PRICES = """
prices = fc.Dataset("prices", source=FetchingMemorySource(key="id"), key="id", change=fc.Full()%(shape)s)
tills = fc.Route(MemoryDestination("tills"), approval=fc.Approval(rules={"unusual": "%(rule)s"}))
prices_flow = fc.Flow("prices-sync", prices, to=[tills])
"""
_PRICE_SHAPE = ', shape={"id": int, "price": Decimal | None, "stock": int, "unit": str, "is_on_sale": bool}'


def _priced(project: Path, rule: str, shape: str = _PRICE_SHAPE, more: str = "") -> None:
    """Writes a flow whose route has one approval rule, its dataset with that shape."""
    text = "from decimal import Decimal" + "\n\n" + _PRICES % {"shape": shape, "rule": rule} + more
    _settings(project, '[settings.api]\nendpoint = "e"')
    _flows(project, deletes="apply", more=text)


@pytest.mark.parametrize("rule", ["unit moves over 30%", "is_on_sale below 1", "unit above 5, hold delivery"])
def test_a_rule_about_a_number_on_a_field_that_is_none_is_an_error(project: Path, fcon: Fcon, rule: str) -> None:
    _priced(project, rule)

    assert _codes(fcon) == [("error", "rule-not-on-a-number")]


def test_the_error_names_the_rule_with_its_field_and_what_it_is(project: Path, fcon: Fcon) -> None:
    _priced(project, "unit moves over 30%")

    _, output = fcon("check")

    assert (
        'error: route tills: the rule unusual, "unit moves over 30%", is about a number, and unit is a text' in output
    )


@pytest.mark.parametrize("rule", ["price moves over 30%", "stock below 1", "unit changes", "any new", "colour above 5"])
def test_a_rule_that_fits_its_field_or_whose_field_the_shape_lacks_passes(project: Path, fcon: Fcon, rule: str) -> None:
    _priced(project, rule)

    assert _codes(fcon) == []


def test_a_rule_about_a_number_passes_where_the_dataset_says_no_shape(project: Path, fcon: Fcon) -> None:
    _priced(project, "unit moves over 30%", shape="")

    assert _codes(fcon) == []


@pytest.mark.parametrize("decorator", ["transform", "transform_table"])
def test_a_rule_about_a_field_the_route_may_have_changed_passes(project: Path, fcon: Fcon, decorator: str) -> None:
    changing = f"\n@tills.{decorator}\ndef to_number(change, ctx):\n    return change\n"
    _priced(project, "unit moves over 30%", more=changing)

    assert _codes(fcon) == []


def test_a_line_that_is_no_rule_is_an_error(project: Path, fcon: Fcon) -> None:
    _priced(project, "price jumps over 30%")

    assert ("error", "bad-rule") in _codes(fcon)


@pytest.mark.parametrize(("deletes", "words"), [("skip", "skips deletes"), ("soft", "marked as deleted")])
def test_a_destination_that_does_not_apply_deletes_is_a_note(
    project: Path, fcon: Fcon, deletes: str, words: str
) -> None:
    _flows(project, deletes=deletes)
    _settings(project, '[settings.api]\nendpoint = "e"')
    code, output = fcon("check")
    assert code == 0 and words in output
    assert _codes(fcon) == [("info", "deletes-not-applied")]


# A dataset transform for the generated flow, what a later change makes it do, and the dataset's raised version.
_TRANSFORM = '''

@records.transform
def clean_name(change, ctx):
    """Each name without the spaces around it."""
    return change
'''
_TRANSFORM_DOES_NOW = "return change if ctx else None"
_RAISED = "change=fc.Full(), transform_version=2"


def _built(project: Path, name: str = "shop-flows-0.1.0.catalog.json") -> Path:
    """Gives the generated flow a transform and writes the catalog `fcon build` would, without building a wheel."""
    with (project / FLOW_MODULE).open("a", encoding="utf-8") as file:
        file.write(_TRANSFORM)
    found = Project(project, "shop-flows", "0.1.0")
    path = project / "dist" / name
    path.parent.mkdir(exist_ok=True)
    write_catalog(path, declarations(found), package="shop-flows", version="0.1.0")
    return path


def _edit(project: Path, old: str, new: str) -> None:
    """Replaces `old` with `new` in the generated flow."""
    module = project / FLOW_MODULE
    module.write_text(module.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def test_a_transform_changed_without_a_new_version_is_a_warning(project: Path, fcon: Fcon) -> None:
    _built(project)
    _edit(project, "return change\n", _TRANSFORM_DOES_NOW + "\n")

    code, output = fcon("check", "--json")

    assert code == 0
    assert json.loads(output)["findings"] == [
        {
            "level": "warning",
            "code": "transform-changed-same-version",
            "where": "dataset orders-sync-records",
            "message": "the transform changed but its transform_version did not, so stored records are not made again",
            "fix": "If the change should remake stored records, raise the dataset's transform_version.",
        }
    ]


def test_a_changed_transform_with_a_raised_version_is_no_warning(project: Path, fcon: Fcon) -> None:
    _built(project)
    _edit(project, "return change\n", _TRANSFORM_DOES_NOW + "\n")
    _edit(project, "change=fc.Full()", _RAISED)

    assert _codes(fcon) == []


def test_a_catalog_that_cannot_be_read_is_no_warning(project: Path, fcon: Fcon) -> None:
    _built(project).write_text('{"datasets": "none"}', encoding="utf-8")
    _edit(project, "return change\n", _TRANSFORM_DOES_NOW + "\n")

    assert _codes(fcon) == []


def test_the_transforms_are_compared_with_the_newest_build(project: Path, fcon: Fcon) -> None:
    older = _built(project, "shop-flows-0.0.9.catalog.json")
    _edit(project, "return change\n", _TRANSFORM_DOES_NOW + "\n")
    newer = project / "dist" / "shop-flows-0.1.0.catalog.json"
    write_catalog(newer, declarations(Project(project, "shop-flows", "0.1.0")), package="shop-flows", version="0.1.0")
    os.utime(older, (0, 0))

    assert _codes(fcon) == []


_LISTING = '''"""Flows of the test: the orders of a shop that lists them all, pushed as events, compared nightly."""
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination


class ListingShop(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block([], last=True)

    def list_all(self, ctx):
        yield fc.Block([], last=True)


orders = fc.Dataset("orders", source=ListingShop(), key="id", change=fc.Events())
orders_flow = fc.Flow("orders-sync", orders, to=[MemoryDestination("warehouse")], schedule="0 3 * * *")
'''


def test_a_scheduled_comparison_of_pushed_data_its_source_cannot_fetch_is_an_error(project: Path, fcon: Fcon) -> None:
    (project / FLOW_MODULE).write_text(_LISTING, encoding="utf-8")

    assert _codes(fcon) == [("error", "comparison-without-fetch")]


def test_a_full_read_its_source_cannot_fetch_is_a_warning(project: Path, fcon: Fcon) -> None:
    (project / FLOW_MODULE).write_text(
        _LISTING.replace("fc.Events()", "fc.Full()").replace(', schedule="0 3 * * *"', "")
    )

    assert _codes(fcon) == [("warning", "full-read-without-fetch")]
