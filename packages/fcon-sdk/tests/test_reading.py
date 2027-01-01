"""Reading a package's declarations by importing it: flows, datasets and routes once each, names declared twice, imports that fail."""

import sys
import textwrap
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import fcon_sdk as fc

FLOWS = """
import fcon_sdk as fc


class Shop(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block(last=True)


class Crm(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "idempotency_key"

    def write_each(self, ctx, change):
        return fc.Outcome("applied")


orders = fc.Dataset("orders", Shop(), key="order_id", change=fc.Full())
customers = fc.Dataset("customers", Shop(), key="customer_id", change=fc.Full())
flow = fc.Flow("orders-sync", orders, to=[Crm("crm")])
same_flow = flow
"""

# A second module of the same package, whose names are its own unless a test changes them.
OTHER = """
import fcon_sdk as fc
from {package}.flows import Crm, Shop

returns = fc.Dataset("returns", Shop(), key="return_id", change=fc.Full())
returns_sync = fc.Flow("returns-sync", returns, to=[Crm("erp")])
"""

type MakePackage = Callable[..., str]


@pytest.fixture
def make_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MakePackage]:
    """Writes a package of the test's own, `{module: code}`, importable by the name it returns."""
    names: list[str] = []
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])

    def make(**modules: str) -> str:
        name = f"package_{uuid.uuid4().hex[:8]}"
        names.append(name)
        folder = tmp_path / name
        folder.mkdir()
        (folder / "__init__.py").write_text("", encoding="utf-8")
        for module, code in modules.items():
            (folder / f"{module}.py").write_text(textwrap.dedent(code).format(package=name), encoding="utf-8")
        return name

    yield make
    for module in [each for each in sys.modules if each.split(".")[0] in names]:
        del sys.modules[module]


def test_a_package_gives_each_flow_dataset_and_route_once(make_package: MakePackage):
    declared = fc.import_declarations(make_package(flows=FLOWS))

    assert [flow.name for flow in declared.flows] == ["orders-sync"]
    assert [dataset.name for dataset in declared.datasets] == ["orders", "customers"]
    assert [route.name for route in declared.routes] == ["crm"]


def test_every_module_of_the_package_is_read(make_package: MakePackage):
    declared = fc.import_declarations(make_package(flows=FLOWS, more=OTHER))

    assert {flow.name for flow in declared.flows} == {"orders-sync", "returns-sync"}
    assert {route.name for route in declared.routes} == {"crm", "erp"}


def test_a_dataset_only_a_flow_holds_is_read_too(make_package: MakePackage):
    package = make_package(
        flows=FLOWS,
        more='import fcon_sdk as fc\nfrom {package}.flows import Crm, Shop\n\nreturns_sync = fc.Flow("returns-sync", '
        'fc.Dataset("returns", Shop(), key="return_id", change=fc.Full()), to=[Crm("erp")])\n',
    )

    declared = fc.import_declarations(package)

    assert "returns" in [dataset.name for dataset in declared.datasets]


def test_two_datasets_of_one_name_are_refused(make_package: MakePackage):
    package = make_package(flows=FLOWS, more=OTHER.replace('"returns", Shop()', '"orders", Shop()'))

    with pytest.raises(fc.FlowCodeError) as caught:
        fc.import_declarations(package)

    assert caught.value.code == "dataset-named-twice"


def test_two_routes_of_one_name_in_the_package_are_refused_saying_to_name_one(make_package: MakePackage):
    package = make_package(flows=FLOWS, more=OTHER.replace('Crm("erp")', 'Crm("crm")'))

    with pytest.raises(fc.FlowCodeError) as caught:
        fc.import_declarations(package)

    assert caught.value.code == "route-named-twice"
    assert "Route(destination, name=...)" in caught.value.fix


def test_two_flows_of_one_name_are_refused(make_package: MakePackage):
    package = make_package(flows=FLOWS, more=OTHER.replace('"returns-sync"', '"orders-sync"'))

    with pytest.raises(fc.FlowCodeError) as caught:
        fc.import_declarations(package)

    assert caught.value.code == "flow-named-twice"


def test_a_module_that_imports_a_missing_one_says_which_is_missing(make_package: MakePackage):
    package = make_package(flows="import duckdb_not_installed_here\n")

    with pytest.raises(fc.FlowCodeError) as caught:
        fc.import_declarations(package)

    assert caught.value.code == "import-failed"
    assert "duckdb_not_installed_here is missing" in caught.value.message
    assert "fcon-sdk[sql]" in caught.value.fix


def test_a_module_that_is_not_there_is_named():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.import_declarations("no_such_flows_module")

    assert caught.value.where == "no_such_flows_module"


def test_a_plain_module_is_read_without_its_package(make_package: MakePackage):
    package = make_package(flows=FLOWS, more=OTHER)

    declared = fc.import_declarations(f"{package}.flows")

    assert [flow.name for flow in declared.flows] == ["orders-sync"]


def test_a_mistake_in_a_declaration_stops_the_reading(make_package: MakePackage):
    package = make_package(flows=FLOWS.replace('key="order_id", ', ""))

    with pytest.raises(fc.FlowCodeError) as caught:
        fc.import_declarations(package)

    assert caught.value.code == "dataset-without-key"
