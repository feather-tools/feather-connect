"""The developer's flow code, and what the flow library does with it: the
flow-library scenarios.

A scenario's words say what the developer wrote; this page object turns them
into a package of the scenario's own (`shop_flows/flows.py`, written in a
folder of its own), then runs a short script against it with the workspace's
Python and its flow library (`uv run --project <repo> python run_flow_code.py
<what>`), the way a developer's own script or test would: write the catalog of
a package version, read a destination's settings from the project's and the
environment's values, check records against the dataset's shape, check the
contract the package targets. The script prints one JSON object; a refusal is
`{"ok": false, "error": {code, where, message, fix}}`. Every code text, name and
expected phrase the steps rely on lives here.

Recording the written catalog is `fcon catalog record`, through the catalog's
own page object, so the product takes the file the library wrote as it is.
"""

import json
import shutil
import os
import subprocess
import tempfile
from pathlib import Path

from support import stack

PACKAGE_MODULE = "shop_flows"
SCRIPT = "run_flow_code.py"
TIMEOUT_S = stack.COMMAND_TIMEOUT_S
SECRET_VALUE = "value-of-the-secret-for-this-scenario"
MASK = "****"
ORDER_TOTAL = "12.00"

# The phrases of the scenarios, as the flow library says them.
NO_KEY = "the dataset %s has no key"
NAME_THE_KEY = "Name the field that identifies a record"
NO_WRITE_MODE = "does not say how it writes"
SET_A_WRITE_MODE = "Set write_mode to one of %s."
WRITE_MODES = ("upsert", "replace_slice", "append")
SLICES_WITH_PARENT = "replaces whole slices and waits for a parent"
UPDATE_OR_LEAVE_OUT = ("update by key", "leave out parent")
NOT_A_WHOLE_NUMBER = "%s set for the environment is %r, not a whole number"
GIVE_A_WHOLE_NUMBER = "Give a whole number, such as %d."
MISSING = "%s is missing"
TARGETS = "the package targets contract %d, and this flow library supports contract %d"
INSTALL = "Install a flow library that supports contract %d"
SETTING = {"batch size": "batch_size", "region": "region", "total": "total"}
SCHEMA_TYPES = {"a whole number": "integer"}

# The script the page object runs: the developer's side of the library.
_RUNNER = '''
import json, sys
from decimal import Decimal

import fcon_sdk as fc
from fcon_sdk.core.shape import check_records

asked = json.loads(sys.stdin.read())
what = sys.argv[1]


def route_named(declared, name):
    return next(route for route in declared.routes if route.name == name)


try:
    if what == "contract":
        fc.check_contract(asked["package"], asked["contract"])
        print(json.dumps({"ok": True}))
        sys.exit(0)
    declared = fc.import_declarations("%(module)s")
    if what == "catalog":
        fc.write_catalog(asked["path"], declared, package=asked["package"], version=asked["version"])
        print(json.dumps({"ok": True}))
    elif what == "settings":
        settings = route_named(declared, asked["route"]).destination.settings
        resolved = settings.resolve(environment=asked["environment"], secrets=asked["secrets"])
        values = {each.name: repr(getattr(resolved.values, each.name)) for each in settings.setting_fields}
        layers = {name: str(layer) for name, layer in resolved.layers.items()}
        print(json.dumps({"ok": True, "values": values, "layers": layers, "printed": repr(resolved.values)}))
    elif what == "shape":
        dataset = declared.datasets[0]
        records = [{"order_id": each, **({"total": Decimal("%(total)s")} if each in asked["with_total"] else {})}
                   for each in asked["orders"]]
        verdict = check_records(dataset.shape, records, dataset.key, fail_read=dataset.on_invalid == "fail_version")
        print(json.dumps({"ok": True, "passing": [r["order_id"] for r in verdict.passing],
                          "set_aside": [[key, list(reasons)] for key, reasons in verdict.set_aside],
                          "failure": verdict.failure}))
except fc.FlowCodeError as err:
    print(json.dumps({"ok": False, "error": {"code": err.code, "where": err.where, "message": err.message,
                                             "fix": err.fix}}))
    sys.exit(1)
''' % {"module": PACKAGE_MODULE, "total": ORDER_TOTAL}

# The scenario's flows module, as a developer writes it.
_MODULE = '''"""The scenario's flow, as a developer writes it."""
from decimal import Decimal
from typing import Literal

import fcon_sdk as fc


class ShopDatabase(fc.Source):
    def __init__(self, table):
        self.table = table

    def read(self, ctx, pos, partition=None):
        yield fc.Block(last=True)


%(settings_class)sclass Crm(fc.Destination):
%(crm_write_mode)s    repeat_safe = "idempotency_key"
%(settings_line)s
    def write_each(self, ctx, change):
        return fc.Outcome("applied")


class Warehouse(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        return fc.Outcome("applied")


orders = %(dataset)s
flow = fc.Flow("%(flow)s", orders, to=[%(routes)s])
'''


def _mode_line(mode):
    """The line of the destination "crm" that says its write mode, none for None."""
    return "" if mode is None else '    write_mode = "%s"\n' % mode


class Outcome:
    """What one run of the script printed and how it ended."""

    def __init__(self, what, exit_code, output, errors, timed_out):
        self.what = what
        self.exit_code = exit_code
        self.output = output
        self.errors = errors
        self.timed_out = timed_out
        try:
            self.answer = json.loads(output.strip().splitlines()[-1]) if output.strip() else {}
        except ValueError:
            self.answer = {}

    def ended_well(self):
        return not self.timed_out and self.exit_code == 0 and self.answer.get("ok") is True

    def error(self):
        return self.answer.get("error") or {}

    def __repr__(self):
        return "`%s %s`: exit %s%s\n%s%s" % (
            SCRIPT, self.what, self.exit_code, " (timed out)" if self.timed_out else "", self.output, self.errors)  # fmt: skip


class FlowCode:
    def __init__(self, world, catalog):
        self.world = world
        self.catalog = catalog  # pages.catalog_commands: `fcon catalog record` and `list`
        self.folder = None
        self.flow = "orders-sync"
        self.dataset = {"name": "orders", "key": "order_id", "day_of": "created_at", "cursor": "updated_at"}
        self.destinations = ["dw", "crm"]
        self.crm = {}  # what the scenario says the crm destination's settings are
        self.shape = None  # [(field, kind)], when declared
        self.fails_read = False
        self.contract = 1
        self.result = None
        self.written = None  # the catalog the library wrote, parsed

    # -- what the developer wrote ------------------------------------------

    def written_flow(self, flow, dataset=None, key=None, day_of=None, cursor=None, destinations=None):
        self.flow = flow
        for part, value in (("name", dataset), ("key", key), ("day_of", day_of), ("cursor", cursor)):
            if value is not None:
                self.dataset[part] = value
        if destinations is not None:
            self.destinations = list(destinations)

    def without_key(self):
        self.dataset["key"] = None

    def crm_says_no_write_mode(self):
        """The destination "crm" says nothing of how it writes."""
        self.crm["write_mode"] = None

    def crm_replaces_slices_with_parent(self):
        """The destination "crm" replaces whole slices, and its route waits for the orders on "crm" as parent."""
        self.crm["write_mode"] = "replace_slice"
        self.crm["parent"] = True

    def _route_text(self, name):
        """How the flow's code names the route to the destination `name`."""
        if name != "crm":
            return 'Warehouse("%s")' % name
        if self.crm.get("parent"):
            return 'fc.Route(Crm("crm"), parent=fc.ParentRoute(orders, "crm", "order_id"))'
        return 'Crm("crm")'

    def crm_settings(self, batch_size=None, region=None, secret=None, secret_optional=False):
        """The settings of the destination "crm": a batch size's default, a
        region's (options, default), a secret's name and whether "crm" can do without it."""
        if batch_size is not None:
            self.crm["batch_size"] = batch_size
        if region is not None:
            self.crm["region"] = region
        if secret is not None:
            self.crm["secret"] = secret
            self.crm["secret_optional"] = secret_optional

    def declares_shape(self, fields, fails_read=False):
        self.shape = fields
        self.fails_read = fails_read

    def targets_contract(self, contract):
        self.contract = contract

    def _settings_class(self):
        lines = []
        if "batch_size" in self.crm:
            lines.append("batch_size: int = %d" % self.crm["batch_size"])
        if "region" in self.crm:
            options, default = self.crm["region"]
            lines.append("region: Literal[%s] = %r" % (", ".join(repr(o) for o in options), default))
        if "secret" in self.crm:
            kind = "fc.Secret | None" if self.crm["secret_optional"] else "fc.Secret"
            lines.append('token: %s = fc.Secret("%s")' % (kind, self.crm["secret"]))
        if not lines:
            return "", ""
        body = "\n".join("    " + line for line in lines)
        return "class CrmSettings(fc.Settings):\n%s\n\n\n" % body, "    settings = CrmSettings\n"

    def _dataset_text(self):
        parts = ['"%s"' % self.dataset["name"], 'source=ShopDatabase("shop.orders")']
        if self.dataset["key"] is not None:
            parts.append('key="%s"' % self.dataset["key"])
        parts += ['partition=fc.ByDay("%s")' % self.dataset["day_of"], 'change=fc.Cursor("%s")' % self.dataset["cursor"]]
        if self.shape is not None:
            python = {"a whole number": "int", "a decimal": "Decimal"}
            parts.append("shape={%s}" % ", ".join('"%s": %s' % (name, python[kind]) for name, kind in self.shape))
        if self.fails_read:
            parts.append('on_invalid="fail_version"')
        return "fc.Dataset(%s)" % ", ".join(parts)

    def module_text(self):
        settings_class, settings_line = self._settings_class()
        routes = ", ".join(self._route_text(name) for name in self.destinations)
        return _MODULE % {
            "settings_class": settings_class,
            "settings_line": settings_line,
            "crm_write_mode": _mode_line(self.crm.get("write_mode", "upsert")),
            "dataset": self._dataset_text(),
            "flow": self.flow,
            "routes": routes,
        }

    # -- running the library -------------------------------------------------

    def _write_package(self):
        if self.folder is None:
            self.folder = Path(tempfile.mkdtemp(prefix="fcon-flow-code-"))
        package = self.folder / PACKAGE_MODULE
        package.mkdir(exist_ok=True)
        (package / "__init__.py").write_text('"""The scenario\'s package."""\n', encoding="utf-8")
        (package / "flows.py").write_text(self.module_text(), encoding="utf-8")
        (self.folder / SCRIPT).write_text(_RUNNER, encoding="utf-8")

    def _run(self, what, asked):
        self._write_package()
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", SCRIPT, what]
        env = {key: value for key, value in os.environ.items() if not key.startswith("FCON_")}
        env["PYTHONPATH"] = str(self.folder)
        env["PYTHONIOENCODING"] = "utf-8"
        timed_out = False
        try:
            done = subprocess.run(  # noqa: S603 - our own uv, our own script
                command, cwd=str(self.folder), env=env, input=json.dumps(asked), capture_output=True,
                text=True, encoding="utf-8", timeout=TIMEOUT_S)  # fmt: skip
            code, out, err = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired as expired:
            timed_out, code, out, err = True, None, expired.stdout or "", expired.stderr or ""
        self.result = Outcome(what, code, out, err, timed_out)
        shown = "python %s %s" % (SCRIPT, what)
        self.world.screen.command(shown, out + err, code)
        return self.result

    def write_catalog(self, package_version):
        package, version = package_version.split(" ")
        self._write_package()
        path = self.folder / ("%s-%s.json" % (package, version))
        result = self._run("catalog", {"path": str(path), "package": package, "version": version})
        self.written = json.loads(path.read_text(encoding="utf-8")) if result.ended_well() else None
        return result

    def record_written(self):
        return self.catalog.record(self.written)

    def read_settings(self, route, environment=None, secrets=None):
        asked = {"route": route, "environment": environment or {}, "secrets": secrets or {}}
        return self._run("settings", asked)

    def read_settings_with_batch_size(self, route, value):
        return self.read_settings(route, environment={"batch_size": value})

    def read_settings_with_secret(self, route, secret):
        return self.read_settings(route, secrets={secret: SECRET_VALUE})

    def check_shape(self, orders, without_total):
        return self._run("shape", {"orders": orders, "with_total": [o for o in orders if o not in without_total]})

    def check_contract(self, package_version):
        return self._run("contract", {"package": package_version.split(" ")[0], "contract": self.contract})

    def close(self):
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)

    # -- what came back ------------------------------------------------------

    def _route_item(self, route):
        items = (self.written or {}).get("routes", [])
        return next((item for item in items if item.get("name") == route), None)

    def describes_setting(self, route, setting, kind, default):
        """Why the written catalog does not describe that setting of the route so, if it does not."""
        item = self._route_item(route)
        if item is None:
            return "the catalog has no route %s: %r" % (route, self.written)
        schema = (item.get("destination") or {}).get("settings_schema") or {}
        described = schema.get("properties", {}).get(SETTING[setting])
        expected = {"type": SCHEMA_TYPES[kind], "default": default}
        return None if described == expected else "expected %r, got %r" % (expected, described)

    def names_secret_without_value(self, route, secret):
        item = self._route_item(route)
        properties = ((item or {}).get("destination") or {}).get("settings_schema", {}).get("properties", {})
        named = [p for p in properties.values() if p.get("x-fcon-secret") == secret]
        if not named:
            return "no setting names the secret %s: %r" % (secret, properties)
        if any("default" in p or "value" in p for p in named):
            return "the secret %s is described with a value: %r" % (secret, named)
        return None

    def in_force(self, setting, value, layer):
        """Why the resolved setting is not that value, set by that layer, if it is not."""
        if not self.result.ended_well():
            return "the settings were not read: %r" % self.result
        name = SETTING[setting]
        got = (self.result.answer["values"].get(name), self.result.answer["layers"].get(name))
        expected = (repr(value), layer)
        return None if got == expected else "expected %r, got %r" % (expected, got)

    def has_no_secret(self, secret):
        """Why the settings were not read without that secret, the only one "crm" names, if they were not."""
        if not self.result.ended_well():
            return "the settings were not read: %r" % self.result
        held = self.result.answer["values"].get("token")
        return None if held == "None" else "the settings hold %s for the secret %s" % (held, secret)

    def shows_secret_masked(self, secret):
        if not self.result.ended_well():
            return "the settings were not read: %r" % self.result
        printed = self.result.answer["printed"]
        if SECRET_VALUE in self.result.output or SECRET_VALUE in printed:
            return "the secret's value was shown: %s" % printed
        return None if (secret in printed and MASK in printed) else "the secret is not shown masked: %s" % printed

    def refused_with(self, message_part=None, fix_part=None, where=None):
        """Why the latest run was not refused with those words, about `where`, if it was not."""
        error = self.result.error()
        if self.result.ended_well() or not error:
            return "expected a refusal: %r" % self.result
        if where is not None and error.get("where") != where:
            return "expected the refusal to be of %r: %r" % (where, error)
        if message_part is not None and message_part not in error.get("message", ""):
            return "expected the message to say %r: %r" % (message_part, error)
        if fix_part is not None and fix_part not in error.get("fix", ""):
            return "expected the fix to say %r: %r" % (fix_part, error)
        return None

    def shape_answer(self):
        if not self.result.ended_well():
            raise AssertionError("the records were not checked: %r" % self.result)
        return self.result.answer

    def goes_on(self, order):
        answer = self.shape_answer()
        return None if order in answer["passing"] else "order %d does not go on: %r" % (order, answer)

    def set_aside_because(self, order, field):
        answer = self.shape_answer()
        reasons = dict((key, reasons) for key, reasons in answer["set_aside"]).get(str(order))
        expected = MISSING % SETTING[field]
        return None if reasons and expected in reasons else "order %d set aside for %r: %r" % (order, expected, answer)

    def read_fails_because(self, order, field):
        answer = self.shape_answer()
        failure = answer.get("failure") or ""
        expected = MISSING % SETTING[field]
        if str(order) in failure and expected in failure and not answer["passing"]:
            return None
        return "expected the read to fail for order %d's %s: %r" % (order, field, answer)
