"""Tests of `fcon run <flow>`: one run in memory, with the project's and the local settings and secrets (design decision 6)."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from fcon_cli.project.run import _route_findings  # pyright: ignore[reportPrivateUsage]
from fcon_sdk.engine import RunResult
from fcon_sdk.engine.results import Hold

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

FLOW_MODULE = "src/shop_flows/orders_sync.py"

# A destination that sends only when its settings and its secret are as the test expects.
_CHECKED = '''"""A flow whose destination checks its settings."""
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource


class CrmSettings(fc.Settings):
    batch_size: int = 500
    token: fc.Secret = fc.Secret("crm_token")


class Crm(MemoryDestination):
    settings = CrmSettings

    def write(self, ctx, block):
        if ctx.settings.batch_size != 7 or ctx.settings.token.reveal() != "%(secret)s":
            raise fc.Fail(f"batch size {ctx.settings.batch_size}")
        return super().write(ctx, block)


records = fc.Dataset("records", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
flow = fc.Flow("orders-sync", records, to=[Crm("crm")])
'''


def _write(project: Path, name: str, text: str) -> None:
    """Writes a file of the project."""
    (project / name).write_text(text, encoding="utf-8")


def test_the_run_prints_its_counts_and_each_route(project: Path, fcon: Fcon) -> None:
    code, output = fcon("run", "orders-sync")
    assert code == 0
    assert output.splitlines() == [
        "ran the flow orders-sync: read 3, added 3, changed 0, unchanged 0, deleted 0, set aside 0, held 0.",
        "orders-sync-destination: received 3, set aside 0, held 0; deliveries: applied.",
    ]


def test_the_json_answer_has_the_counts_and_the_routes(project: Path, fcon: Fcon) -> None:
    code, output = fcon("run", "--json", "orders-sync")
    answer = json.loads(output)
    assert (code, answer["flow"], answer["counts"]["added"]) == (0, "orders-sync", 3)
    assert answer["routes"] == [
        {
            "name": "orders-sync-destination",
            "received": 3,
            "set_aside": [],
            "holds": [],
            "deliveries": [{"state": "applied", "reason": None}],
        }
    ]


def test_a_flow_the_project_lacks_is_used_wrongly(project: Path, fcon: Fcon) -> None:
    code, output = fcon("run", "returns-sync")
    assert code == 2 and "the project has no flow returns-sync" in output and "orders-sync" in output
    _write(project, FLOW_MODULE, '"""No flow yet."""\n')
    code, output = fcon("run", "returns-sync")
    assert code == 2 and "fcon new flow" in output


def test_the_local_settings_lie_over_the_projects_and_give_the_secret(project: Path, fcon: Fcon) -> None:
    _write(project, FLOW_MODULE, _CHECKED % {"secret": "from-the-file"})
    with (project / "fcon.toml").open("a", encoding="utf-8") as file:
        file.write("\n[settings.crm]\nbatch_size = 3\n")
    _write(project, "fcon.local.toml", '[settings.crm]\nbatch_size = 7\n[secrets]\ncrm_token = "from-the-file"\n')
    code, output = fcon("run", "orders-sync")
    assert code == 0 and "crm: received 1," in output


def test_a_secret_from_the_environment_wins_over_the_local_file(
    project: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(project, FLOW_MODULE, _CHECKED % {"secret": "from-the-environment"})
    _write(project, "fcon.local.toml", '[settings.crm]\nbatch_size = 7\n[secrets]\ncrm_token = "from-the-file"\n')
    monkeypatch.setenv("FCON_SECRET_CRM_TOKEN", "from-the-environment")
    assert fcon("run", "orders-sync")[0] == 0


def test_a_secret_with_no_value_stops_the_run_before_it_reads(project: Path, fcon: Fcon) -> None:
    _write(project, FLOW_MODULE, _CHECKED % {"secret": "x"})
    code, output = fcon("run", "orders-sync")
    assert code == 1 and "the secret crm_token has no value" in output and "ran the flow" not in output


def test_a_failed_delivery_is_an_error(project: Path, fcon: Fcon) -> None:
    _write(project, FLOW_MODULE, _CHECKED % {"secret": "x"})
    _write(project, "fcon.local.toml", '[secrets]\ncrm_token = "x"\n')
    code, output = fcon("run", "orders-sync")
    assert code == 1 and "the delivery failed: batch size 500 [delivery-failed]" in output


def test_a_failed_read_is_an_error(project: Path, fcon: Fcon) -> None:
    text = (project / FLOW_MODULE).read_text(encoding="utf-8")
    text = text.replace('FetchingMemorySource(SAMPLE, key="id")', "Broken()")
    text = text.replace(
        "\nSAMPLE",
        '\n\nclass Broken(fc.Source):\n    def read(self, ctx, pos, partition=None):\n        raise OSError("the shop is down")\n\n\nSAMPLE',
        1,
    )
    _write(project, FLOW_MODULE, text)
    code, output = fcon("run", "orders-sync")
    assert code == 1 and "the read failed" in output and "the shop is down" in output


def test_a_mistake_in_the_code_or_the_files_stops_the_run(project: Path, fcon: Fcon) -> None:
    _write(project, "fcon.toml", "contract = \n")
    assert fcon("run", "orders-sync")[0] == 1
    _write(project, "fcon.toml", "contract = 1\n")
    _write(project, "pyproject.toml", "[project]\n")
    assert fcon("run", "orders-sync")[0] == 1
    _write(project, "pyproject.toml", '[project]\nname = "shop-flows"\nversion = "0.1.0"\n')
    _write(project, FLOW_MODULE, "import shop_api_client\n")
    code, output = fcon("run", "orders-sync")
    assert code == 1 and "import-failed" in output


def test_holds_are_warnings() -> None:
    result = RunResult(by_route_holds={"dw": [Hold("1002", "delete", "too many deletes")]})
    [finding] = _route_findings("dw", result)
    assert (finding.level, finding.code) == ("warning", "held")
    assert finding.message == "the delete of record 1002 waits for approval: too many deletes"


_LEAKY = '''"""A flow whose source fails with its secret in the error."""
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination


class ShopSettings(fc.Settings):
    token: fc.Secret = fc.Secret("shop_token")


class Shop(fc.Source):
    settings = ShopSettings

    def read(self, ctx, pos, partition=None):
        raise OSError(f"401 for https://shop/api?token={ctx.settings.token.reveal()}")


records = fc.Dataset("records", source=Shop(), key="id", change=fc.Full())
flow = fc.Flow("orders-sync", records, to=[MemoryDestination("dw")])
'''


def test_a_secrets_value_is_masked_in_the_text_and_the_json(project: Path, fcon: Fcon) -> None:
    _write(project, FLOW_MODULE, _LEAKY)
    _write(project, "fcon.local.toml", '[secrets]\nshop_token = "tok-12345"\n')
    for arguments in (("run", "orders-sync"), ("run", "--json", "orders-sync")):
        code, output = fcon(*arguments)
        assert code == 1 and "tok-12345" not in output and "token=****" in output


def test_the_flows_connectors_import_the_package_while_the_flow_runs(project: Path, fcon: Fcon) -> None:
    _write(project, "src/shop_flows/helper.py", '"""A helper."""\nOUTCOME = "applied"\n')
    text = (
        (project / FLOW_MODULE)
        .read_text(encoding="utf-8")
        .replace('MemoryDestination("orders-sync-destination")', 'Lazy("orders-sync-destination")')
    )
    lazy = (
        "class Lazy(MemoryDestination):\n"
        "    def write_each(self, ctx, change):\n"
        "        from shop_flows.helper import OUTCOME\n"
        "        return fc.Outcome(OUTCOME)\n\n\n"
    )
    text = text.replace("SAMPLE = [", lazy + "SAMPLE = [", 1)
    _write(project, FLOW_MODULE, text)
    code, output = fcon("run", "orders-sync")
    assert code == 0 and "orders-sync-destination: received 3," in output, output
