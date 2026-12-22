"""The connections scenarios' package: "shop-flows", whose dataset "prices" reads
through the connection "erp-prices", and the ERP it pretends to reach.

This page object writes the package into a folder of the scenario's own, laid
out as `fcon new` lays one out (`pyproject.toml`, `fcon.toml`,
`src/shop_flows/`), has the flow library write its definitions from the code
(`fcon_sdk.write_catalog`) and records them with `fcon catalog record`, through
the catalog's page object, on the scenario's own database. A worker and
`fcon connections test --package` run on the same folder.

The source's settings, as the scenario's words declare them:

- `base_address`, a text with the code's default (the words may give another);
- `client_id`, a text without one;
- `batch_size`, a whole number with a default, only when the words name it;
- `api_key`, the secret `erp-api-key`.

For the webhooks scenario the package instead declares the dataset "orders",
sent by the shop's webhook through the connection "shop-orders"
(`fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256")`):
its one secret is the webhook's, and nothing is read from the shop.

The pretend ERP accepts one key, ACCEPTED_KEY. The source's `test` signs in
with the secret's value and raises "the ERP refused the key" for any other
one. Its read logs the key through `ctx.log` (the product must mask it) and
gives one record noting the base address it used, whether the key was the
accepted one, and the key's SHA-256 digest, never the key itself, so a step
can tell which key the read got.

Every name, code text and phrase the steps rely on lives here.
"""

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from support import stack

PACKAGE = "shop-flows"
MODULE = "shop_flows"
VERSION = "1.0"
DATASET = "prices"
FLOW = "prices-out"
CONNECTION = "erp-prices"
SECRET = "erp-api-key"
CODE_BASE_ADDRESS = "https://erp.example.test/api"
ACCEPTED_KEY = "k3y-0f-the-trial"  # the key the pretend ERP accepts
REFUSED_KEY = "wr0ng-key-0f-the-trial"  # a key it refuses
ERP_REFUSED = "the ERP refused the key"
SIGNING_IN = "signing in to the ERP with the key"  # the read's log line, followed by the key

# The webhooks scenario's dataset, its connection and the webhook's secret.
WEBHOOK_DATASET = "orders"
WEBHOOK_FLOW = "orders-out"
WEBHOOK_CONNECTION = "shop-orders"
WEBHOOK_SECRET = "shop_webhook"
WEBHOOK_SIGNATURE = "hmac-sha256"

# The settings a scenario's words name, by their field names in the code.
SETTING_FIELDS = {"base address": "base_address", "client id": "client_id", "batch size": "batch_size"}
BATCH_SIZE_DEFAULT = 500

# What the read's record says.
USED_BASE_ADDRESS = "base_address"
KEY_ACCEPTED = "key_accepted"
KEY_DIGEST = "key_sha256"

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "Prices read from a pretend ERP through a connection: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]
"""

_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_INIT = '"""Prices read from a pretend ERP through the connection %(connection)s: written by the acceptance suite."""\n'

_MODULE = '''"""Prices read from a pretend ERP through the connection %(connection)s: version %(version)s.

The ERP accepts one key. Testing the connection signs in with the secret %(secret)s and is
refused with any other key. A read logs the key (the hub masks it) and gives one record noting
the base address it used, whether the key was the accepted one, and the key's SHA-256 digest.
"""

import hashlib

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

ACCEPTED_KEY = %(accepted)r


class ErpSettings(fc.Settings):
    """What an operator sets for the ERP: where it is, who we are, and the key."""

    base_address: str = %(base_address)r
    client_id: str
%(batch_size)s    api_key: fc.Secret = fc.Secret("%(secret)s")


class ErpPrices(MemorySource):
    """The ERP's prices, read through the connection %(connection)s."""

    connection = "%(connection)s"
    settings = ErpSettings

    def test(self, ctx):
        """Signs in with the key: the ERP refuses any but the one it accepts."""
        if ctx.settings.api_key.reveal() != ACCEPTED_KEY:
            raise fc.Fail("%(refused)s")

    def read(self, ctx, pos, partition=None):
        """One record saying which base address and which key the read got, the key logged on the way."""
        key = ctx.settings.api_key.reveal()
        ctx.log.warning("%(signing_in)s %%s", key)
        self.put({
            "id": 1,
            "%(used_base)s": ctx.settings.base_address,
            "%(accepted_field)s": key == ACCEPTED_KEY,
            "%(digest_field)s": hashlib.sha256(key.encode("utf-8")).hexdigest(),
        })
        yield from super().read(ctx, pos, partition)


prices = fc.Dataset("%(dataset)s", source=ErpPrices(key="id"), key="id", change=fc.Full())
prices_flow = fc.Flow("%(flow)s", prices, to=[MemoryDestination("prices-destination")])
'''

_WEBHOOK_MODULE = '''"""Orders sent by the shop's webhook through the connection %(connection)s: version %(version)s.

The shop signs each request with the secret %(secret)s, which an operator sets on the hub.
"""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination


class ShopOrders(fc.Source):
    """The shop, sending its orders to the hub's webhook: nothing is read from it."""

    connection = "%(connection)s"


orders = fc.Dataset("%(dataset)s", source=ShopOrders(), key="order_id",
                    change=fc.Events(secret=fc.Secret("%(secret)s"), signature="%(signature)s"))
orders_flow = fc.Flow("%(flow)s", orders, to=[MemoryDestination("orders-destination")])
'''

_CATALOG_SCRIPT = """
import sys
import fcon_sdk as fc

fc.write_catalog(sys.argv[1], fc.import_declarations(sys.argv[2]), package=sys.argv[3], version=sys.argv[4])
"""


def digest(key):
    """The SHA-256 digest of a key, as the read's record notes it."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class ConnectionProject:
    """The scenario's package, written, its definitions recorded, and what its read noted."""

    def __init__(self, world, catalog):
        self.world = world
        self.catalog = catalog
        self._parent = None
        self.recorded = False
        self.base_address = CODE_BASE_ADDRESS
        self.with_batch_size = False
        self.webhook = False  # the dataset "orders", sent by the shop's webhook, instead of "prices"

    @property
    def folder(self):
        """The package's folder: workers and `fcon connections test` run on it."""
        if self._parent is None:
            self._parent = Path(tempfile.mkdtemp(prefix="fcon-connections-"))
        return self._parent / PACKAGE

    @property
    def dataset(self):
        """The dataset's name in the catalog: "shop-flows.prices" (the webhooks scenario's: "shop-flows.orders")."""
        return "%s.%s" % (PACKAGE, WEBHOOK_DATASET if self.webhook else DATASET)

    def close(self):
        if self._parent is not None:
            shutil.rmtree(self._parent, ignore_errors=True)

    def _write(self):
        names = {
            "package": PACKAGE, "version": VERSION, "connection": CONNECTION, "secret": SECRET,
            "accepted": ACCEPTED_KEY, "base_address": self.base_address, "refused": ERP_REFUSED,
            "signing_in": SIGNING_IN, "used_base": USED_BASE_ADDRESS, "accepted_field": KEY_ACCEPTED,
            "digest_field": KEY_DIGEST, "dataset": DATASET, "flow": FLOW,
            "batch_size": "    batch_size: int = %d\n" % BATCH_SIZE_DEFAULT if self.with_batch_size else "",
        }  # fmt: skip
        code = self.folder / "src" / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (self.folder / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_INIT % names, encoding="utf-8")
        if self.webhook:
            webhook = {"connection": WEBHOOK_CONNECTION, "version": VERSION, "secret": WEBHOOK_SECRET,
                       "signature": WEBHOOK_SIGNATURE, "dataset": WEBHOOK_DATASET, "flow": WEBHOOK_FLOW}  # fmt: skip
            (code / "flows.py").write_text(_WEBHOOK_MODULE % webhook, encoding="utf-8")
        else:
            (code / "flows.py").write_text(_MODULE % names, encoding="utf-8")

    def _definitions(self):
        """The package's definitions, written by the flow library from its code."""
        path = self.folder.parent / ("%s-%s.definitions.json" % (PACKAGE, VERSION))
        script = self.folder.parent / "write_definitions.py"
        script.write_text(_CATALOG_SCRIPT, encoding="utf-8")
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(script),
                   str(path), MODULE, PACKAGE, VERSION]  # fmt: skip
        env = stack.fcon_environment({"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(self.folder / "src")})
        done = subprocess.run(  # noqa: S603 - our own uv, our own script
            command, cwd=str(self.folder.parent), env=env, capture_output=True, text=True, encoding="utf-8",
            timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        if done.returncode != 0:
            raise AssertionError("the flow library did not write the definitions of %s %s:\n%s%s"
                                 % (PACKAGE, VERSION, done.stdout, done.stderr))  # fmt: skip
        return json.loads(path.read_text(encoding="utf-8"))

    def record(self, base_address=CODE_BASE_ADDRESS, with_batch_size=False, webhook=False):
        """As setup: the package written with those settings (or its orders sent by a webhook) and recorded."""
        self.base_address = base_address
        self.with_batch_size = with_batch_size
        self.webhook = webhook
        self._write()
        result = self.catalog.record(self._definitions())
        if not result.ended_well():
            raise AssertionError("%s %s was not recorded: %r" % (PACKAGE, VERSION, result))
        self.recorded = True
        how = "is sent by a webhook through" if webhook else "reads through"
        self.world.screen.note("%s %s recorded: %s %s the connection %s"
                               % (PACKAGE, VERSION, self.dataset, how, WEBHOOK_CONNECTION if webhook else CONNECTION))  # fmt: skip

    def record_as(self, package_version, **declared):
        """As setup: the package, named as the words name it ("shop-flows 1.0"), recorded with those settings."""
        if package_version != "%s %s" % (PACKAGE, VERSION):
            raise AssertionError("the connections scenarios' package is %s %s, not %s" % (PACKAGE, VERSION,
                                                                                           package_version))
        self.record(**declared)

    def ensure_recorded(self):
        """The package recorded as the words declare it by default, unless the scenario has recorded it."""
        if not self.recorded:
            self.record()
