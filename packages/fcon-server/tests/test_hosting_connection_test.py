"""A connection's test through a package host, from the supervisor's side (connection-secrets decision 6).

The supervisor sends the host one `test` frame with the connection's values; the host answers
`end`: ok, failed with a reason, or no test. Its reason is masked of the request's secrets; a
host that gives no answer within the time limit is stopped. Most tests start a real host on a
package module written for the test; a host that breaks the rules is a scripted stand-in.
"""

import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from server_kit import ScriptedHost

from fcon_server.hosting.process import HostProcess, start_host
from fcon_server.hosting.session import ConnectionTestEnding, ConnectionTestRequest, run_test

KEY = "k3y-0f-the-trial"

ERP = """
import time

import fcon_sdk as fc


class ErpSettings(fc.Settings):
    base_address: str = "https://erp.example.test/api"
    api_key: fc.Secret = fc.Secret("erp-api-key")


class Prices(fc.Source):
    connection = "erp-prices"
    settings = ErpSettings

    def read(self, ctx, pos, partition=None):
        yield fc.Block(last=True)

    def test(self, ctx):
        ctx.log.info("signing in to %s with %s", ctx.settings.base_address, ctx.settings.api_key.reveal())
        if ctx.settings.base_address.endswith("/slow"):
            time.sleep(30)
        if ctx.settings.api_key.reveal() != "k3y-0f-the-trial":
            raise fc.Fail("the ERP refused the key " + ctx.settings.api_key.reveal())


prices = fc.Dataset("prices", source=Prices(), key="sku", change=fc.Full())
"""


@dataclass
class Package:
    """A package folder for the test, and the module it holds."""

    folder: Path
    module: str = ""

    def write(self, code: str) -> None:
        self.module = f"shop_flows_{uuid.uuid4().hex}"
        (self.folder / f"{self.module}.py").write_text(code, encoding="utf-8")

    def request(self, **changes: object) -> ConnectionTestRequest:
        request = ConnectionTestRequest(
            "shop-flows", 1, (self.module,), "dataset", "prices", "erp-prices", secrets={"erp-api-key": KEY}
        )
        return replace(request, **changes)  # pyright: ignore[reportArgumentType]  # the test's own changes


@pytest.fixture
def package(tmp_path: Path) -> Package:
    written = Package(tmp_path)
    written.write(ERP)
    return written


@pytest.fixture
def host(package: Package) -> Iterator[HostProcess]:
    running = start_host([str(package.folder)])
    yield running
    running.close()


def test_a_connector_whose_test_returns_is_ok(package: Package, host: HostProcess):
    assert run_test(host, package.request()) == ConnectionTestEnding("ok")


def test_a_failed_test_gives_its_reason_masked(package: Package, host: HostProcess):
    ending = run_test(host, package.request(secrets={"erp-api-key": "wr0ng-key-0f-the-trial"}))

    assert ending == ConnectionTestEnding("failed", "the ERP refused the key ****")


def test_the_connectors_test_gets_the_requests_settings(
    package: Package, host: HostProcess, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="fcon.hosting")

    run_test(host, package.request(settings={"environment": {"base_address": "https://test.example.test"}}))

    assert "signing in to https://test.example.test with ****" in caplog.text
    assert KEY not in caplog.text


def test_a_connector_without_a_test_says_so(package: Package, host: HostProcess):
    package.write(ERP.replace("    def test(self, ctx):", "    def checked(self, ctx):"))

    assert run_test(host, package.request(modules=(package.module,))) == ConnectionTestEnding("no_test")


def test_a_host_with_no_answer_within_the_time_limit_is_stopped(package: Package, host: HostProcess):
    request = package.request(settings={"environment": {"base_address": "https://erp.example.test/slow"}})

    ending = run_test(host, request, time_limit_s=0.5)

    assert ending == ConnectionTestEnding("failed", "no answer within 0.5 s")
    assert host.stopped_for == "time_limit"


def test_a_host_that_ends_without_an_answer_failed_the_test(package: Package, host: HostProcess):
    package.write(ERP.replace("time.sleep(30)", "import os; os._exit(70)"))
    request = package.request(
        modules=(package.module,), settings={"environment": {"base_address": "https://erp.example.test/slow"}}
    )

    assert run_test(host, request) == ConnectionTestEnding(
        "failed", "the package host ended without an answer (exited)"
    )


def test_a_host_that_breaks_the_protocol_is_stopped_and_the_test_failed():
    host = ScriptedHost(({"type": "block"}, b""))

    ending = run_test(host, ConnectionTestRequest("shop-flows", 1, ("shop_flows",), "dataset", "prices", "erp-prices"))

    assert ending == ConnectionTestEnding("failed", "the package host broke the protocol: the host sent block")
    assert host.stopped_for == "protocol"


def test_a_host_that_is_gone_failed_the_test():
    host = ScriptedHost(broken=True)

    ending = run_test(host, ConnectionTestRequest("shop-flows", 1, ("shop_flows",), "dataset", "prices", "erp-prices"))

    assert ending == ConnectionTestEnding("failed", "the package host ended without an answer (exited)")


def test_a_host_that_says_it_crashed_failed_the_test():
    host = ScriptedHost(({"type": "crash"}, b""))

    ending = run_test(host, ConnectionTestRequest("shop-flows", 1, ("shop_flows",), "dataset", "prices", "erp-prices"))

    assert ending == ConnectionTestEnding("failed", "the package host ended without an answer (exited)")
