"""Writing a package version's catalog: the definitions file `fcon catalog record` reads (#31 point 2; design decision 2).

The file is JSON: `package`, `version`, and the lists `flows`, `datasets` and `routes`, each item
named `<package>.<local name>`. What the code decides is kept in the item as plain data: a
dataset's source, key, partition fields, change detection and shape, and a polled dataset's
webhooks (`pushes`) and full comparison (`compare`), each only when given (#207); a route's destination,
write mode and parent; what a flow waits for (`ready`). A dataset read from a table of slices lists its rows with their sources
(`slices`), and its flow lists the rows' slices with their schedules, which the scheduler reads. A source's or destination's own settings are described by its
`settings_schema` (JSON Schema, a secret by its name only), so the server checks an operator's
values without importing the code. The code's values of operator settings go under `settings`:
a flow's `schedule`, a cursor's overlap as the dataset's `look-back`, a comparison's schedule as its
`full-comparison-schedule`, the `batch-size` a route's
destination asks for, and a route's approval, a line per rule. What of that approval is required is the route's `approval_required`; neither is
written for a route that says nothing of it. A connector's
`connection` is written only when it names one, so the definitions (and their checksum) of code
that names none are unchanged (connection-secrets decision 1); a route's `budget` likewise, only
when it names one (call-budgets, decision 1). A connector bound from a connector
package's stream or operation (`fcon_sdk.kit`) also has its `binding` (package, version, stream or
operation, whether the flow's own and what it builds on) and the connection's `side` it uses, and,
when the package's connection signs in with OAuth2, its `sign_in` as names, its settings schema
marking each sign-in field `x-fcon-sign-in` (oauth2-tokens, design decision 1); the
top-level `connector_packages` lists each package bound, with its version, capabilities, streams
and operations. Both are written only when the code binds a package, so the definitions (and their
checksum) of code that binds none are unchanged (ADR 0041). No secret's value is ever written. Each dataset transform has a fingerprint of its code, a hash of
its parsed source, which `fcon check` compares with the last build's (design decision 6).
"""

import ast
import hashlib
import inspect
import json
import re
import textwrap
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import cast

from fcon_sdk.change_detection import Cursor, Events, length_setting
from fcon_sdk.connectors import Destination, Source, implements
from fcon_sdk.core.gate_policy import Required
from fcon_sdk.core.shape import shape_json
from fcon_sdk.declarations import Dataset, Flow, Ready, Route, Slices
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit import Binding
from fcon_sdk.reading import Declarations

type Item = dict[str, object]

_PACKAGE = re.compile(r"[a-z][a-z0-9-]{0,63}")  # the catalog's rule for a package's name, and a connection's


def _qualified(function: Callable[..., object] | type) -> str:
    """A function's or class's importable name: `shop_flows.flows.clean`."""
    return f"{function.__module__}.{function.__qualname__}"


def _fingerprint(function: Callable[..., object]) -> str | None:
    """A hash of the function's parsed source, so comments and layout do not count; None when it cannot be read."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    except OSError, TypeError, SyntaxError:  # a builtin, code with no file, or a lambda's partial line
        return None
    return hashlib.sha256(ast.dump(tree).encode()).hexdigest()


def _connection(connector: Source | Destination) -> Item:
    """The connector's `connection` item, empty when it names none.

    Raises `FlowCodeError` for a name the catalog cannot take.
    """
    name = connector.connection
    if name is None:
        return {}
    if not _PACKAGE.fullmatch(name):
        raise FlowCodeError(
            "bad-connection-name",
            _qualified(type(connector)),
            f"{name!r} cannot name a connection",
            "A connection name is a letter, then up to 63 of a-z, 0-9 and -, such as erp-prices.",
        )
    return {"connection": name}


def _binding(connector: Source | Destination) -> Item:
    """The connector's `binding` and the connection's `side` it uses; empty when it was bound from no package."""
    binding = connector.binding
    if binding is None:
        return {}
    made_from = {"package": binding.package.name, "version": binding.version, binding.kind: binding.name}
    return {"binding": made_from | {"own": binding.own, "based_on": binding.based_on}, "side": binding.side}


def _sign_in(connector: Source | Destination) -> Item:
    """The connector's package's `sign_in`, as names; empty when it was bound from no package, or one that signs in no way."""
    sign_in = None if connector.binding is None else connector.binding.package.sign_in
    return {} if sign_in is None else {"sign_in": sign_in.as_json()}


def _settings_schema(connector: Source | Destination) -> Item | None:
    """The connector's settings' JSON Schema: a package's connection's with its sign-in fields marked; None without settings."""
    if connector.binding is not None:
        return connector.binding.package.connection_schema()
    settings = connector.settings
    return None if settings is None else settings.schema()


def _connector(connector: Source | Destination) -> Item:
    """A source or destination as the catalog keeps it: its class, what it describes itself by, its settings, its connection, its binding, its sign-in."""
    return (
        {
            "class": _qualified(type(connector)),
            "described": connector.describe(),
            "settings_schema": _settings_schema(connector),
        }
        | _connection(connector)
        | _binding(connector)
        | _sign_in(connector)
    )


def _source(source: Source) -> Item:
    """A dataset's source, with the optional reads it implements."""
    optional = [method for method in ("partitions", "fetch", "list_all") if implements(source, method)]
    return {**_connector(source), "implements": optional}


def _destination(destination: Destination) -> Item:
    """A route's destination: how it is repeat-safe, its deletes, how long it remembers a key, whether it reverses."""
    memory = destination.key_memory
    return {
        **_connector(destination),
        "repeat_safe": destination.repeat_safe,
        "deletes": destination.deletes,
        "key_memory": None if memory is None else length_setting(memory),
        "can_reverse": implements(destination, "reverse"),
    }


def _webhooks(dataset: Dataset) -> Events | None:
    """The events a dataset takes by webhook: its change when it is pushed, else its `pushes=`, else None."""
    return dataset.change if isinstance(dataset.change, Events) else dataset.pushes


def _webhook_connection(dataset: Dataset) -> None:
    """Refuse a webhook secret on a source that names no connection: the secret is the connection's.

    Raises `FlowCodeError` (`webhook-without-connection`).
    """
    webhooks = _webhooks(dataset)
    source = dataset.source
    secret = None if webhooks is None else webhooks.secret
    if secret is not None and isinstance(source, Source) and source.connection is None:
        raise FlowCodeError(
            "webhook-without-connection",
            f"Dataset({dataset.name!r})",
            f"its webhook secret {secret.name!r} needs a connection to belong to, and its source names none",
            'Name the connection on the source, such as connection = "shop-orders".',
        )


def _refuse_shared_webhooks(datasets: Sequence[Dataset]) -> None:
    """Refuse two datasets whose webhooks share a connection's secret: a request signed for one would be taken by the other.

    Raises `FlowCodeError` (`shared-webhook-secret`).
    """
    first: dict[tuple[str, str], str] = {}
    for dataset in datasets:
        webhooks, source = _webhooks(dataset), dataset.source
        if not (webhooks is not None and webhooks.secret is not None and isinstance(source, Source)):
            continue
        place = (str(source.connection), webhooks.secret.name)
        if place in first:
            raise FlowCodeError(
                "shared-webhook-secret",
                f"Dataset({dataset.name!r})",
                f"its webhook secret {place[1]!r} of the connection {place[0]!r} is also {first[place]!r}'s, so a"
                " request signed for one would be taken by the other",
                'Give each dataset its own webhook secret, such as Secret("orders_webhook") and Secret("refunds_webhook").',
            )
        first[place] = dataset.name


def _event_kind(dataset: Dataset) -> str | None:
    """How the dataset takes events: `trigger` by key, fetching each record; `full` with the record; None takes none.

    A pushed dataset takes either, as its source fetches or not; a polled one with webhooks or a
    comparison takes them by key when its source fetches (#207 decision 1).
    """
    source = dataset.source
    if not isinstance(source, Source):
        return None
    fetches = implements(source, "fetch")
    if isinstance(dataset.change, Events):
        return "trigger" if fetches else "full"
    triggered = dataset.pushes is not None or dataset.compare is not None
    return "trigger" if triggered and fetches else None


def _triggers(dataset: Dataset) -> Item:
    """A polled dataset's other triggers, `pushes` and `compare`, each written only when given.

    So the definitions (and their checksum) of a dataset that gives neither are unchanged.
    """
    item: Item = {}
    if dataset.pushes is not None:
        item["pushes"] = dataset.pushes.as_json()
    if dataset.compare is not None:
        item["compare"] = dataset.compare.as_json()
    return item


def _dataset_settings(dataset: Dataset) -> dict[str, str]:
    """The code's values of the dataset's settings: a cursor's overlap as its look-back, a comparison's schedule."""
    change, compare = dataset.change, dataset.compare
    settings = {"look-back": length_setting(change.overlap)} if isinstance(change, Cursor) and change.overlap else {}
    if compare is not None:
        settings["full-comparison-schedule"] = str(compare.as_json()["schedule"])
    return settings


def _table(table: Slices) -> Item:
    """A dataset's table of slices: its field, each row's name and source, and that its host fetches through a row's source.

    A package built with an earlier library says nothing of that, and its host can't: it counts
    as having no fetch (newest-version-wins, design decision 7).
    """
    # every row of a dataset's table has a source (`Slices.needing`)
    rows = [{"name": row.name, "source": _source(cast(Source, row.source))} for row in table.rows]
    return {"field": table.field, "rows": rows, "fetches_by_row": True}


def _dataset(full: Callable[[str], str], dataset: Dataset) -> Item:
    """A dataset's catalog item; one read from a table has no source of its own, and lists its rows instead."""
    _webhook_connection(dataset)
    change = dataset.change
    source = dataset.source
    shape = dataset.declared_shape
    item: Item = {"name": full(dataset.name)}
    if dataset.renamed_from:
        item["renamed_from"] = full(dataset.renamed_from)
    if isinstance(source, Slices):
        item["slices"] = _table(source)
    return item | {
        "source": _source(source) if isinstance(source, Source) else None,
        "key": dataset.key_field,
        "partition": [vars(field) for field in dataset.scheme.fields],
        "time_zone": dataset.scheme.time_zone,
        "change": None if change is None else change.as_json(),
        **_triggers(dataset),
        "event_kind": _event_kind(dataset),
        "shape": None if shape is None else shape_json(shape),
        "on_invalid": dataset.on_invalid,
        "personal": list(dataset.personal),
        "person_key": dataset.person_key,
        "budget": dataset.budget,
        "transform_version": dataset.transform_version,
        "transforms": [_qualified(each) for each in dataset.transforms],
        "transform_fingerprints": {
            _qualified(each): found for each in dataset.transforms if (found := _fingerprint(each)) is not None
        },
        "fingerprint_exclude": list(dataset.fingerprint_exclude),
        "allow_empty": dataset.allow_empty,
        "partition_labels": None if dataset.partition_labels is None else _qualified(dataset.partition_labels),
        "settings": _dataset_settings(dataset),
    }


def _route(full: Callable[[str], str], flow: Flow, route: Route) -> Item:
    """A route's catalog item."""
    item: Item = {"name": full(route.local_name)}
    if route.renamed_from:
        item["renamed_from"] = full(route.renamed_from)
    per_block = route.connector.records_per_block
    if settings := ({} if per_block is None else {"batch-size": str(per_block)}) | route.approval_settings:
        item["settings"] = settings
    if (required := route.approval_required) != Required():
        item["approval_required"] = required.as_json()
    parent = route.parent
    return (
        item
        | {
            "flow": full(flow.name),
            "dataset": full(flow.dataset.name),
            "destination": _destination(route.connector),
            "write_mode": route.write_mode,
            "dedupe_key": route.dedupe_key,
            "parent": None
            if parent is None
            else {"dataset": full(parent.dataset.name), "route": full(parent.route), "link_field": parent.link_field},
            "priority": route.priority,
            "transforms": [_qualified(each) for each in route.transforms],
            "table_transforms": [_qualified(each) for each in route.table_transforms],
        }
        | ({} if route.budget is None else {"budget": route.budget})
        | ({} if route.review is None else {"review": route.review.as_json()})
    )


def _ready(full: Callable[[str], str], ready: Ready) -> Item:
    """What a flow waits for, as the catalog keeps it: each dataset and the route it must be delivered through, or None."""
    return {
        "datasets": [
            {"dataset": full(dataset.name), "route": None if route is None else full(route)}
            for dataset, route in ready.waited_for
        ],
        "period": ready.period,
        "time_zone": ready.time_zone,
        "split": ready.split,
        "quiet": None if ready.quiet is None else length_setting(ready.quiet),
    }


def _flow(full: Callable[[str], str], flow: Flow) -> Item:
    """A flow's catalog item; one over a table lists its rows' slices, each with its own schedule or None.

    A flow that waits for its datasets has its `ready` item; one that does not has none, so its
    definitions (and their checksum) are unchanged.
    """
    item: Item = {
        "name": full(flow.name),
        "dataset": full(flow.dataset.name),
        "routes": [full(route.local_name) for route in flow.routes],
        "settings": {} if flow.schedule is None else {"schedule": flow.schedule},
    }
    if flow.table is not None:
        field = flow.table.field
        item["slices"] = [{"values": {field: row.name}, "schedule": row.schedule} for row in flow.table.rows]
    if flow.when_ready is not None:
        item["ready"] = _ready(full, flow.when_ready)
    return item


def _connectors(declarations: Declarations) -> Iterator[Source | Destination]:
    """Every source and destination the declarations use, in the catalog's order: datasets' (a table's rows'), then routes'."""
    for dataset in declarations.datasets:
        source = dataset.source
        # every row of a dataset's table has a source (`Slices.needing`)
        yield from (cast(Source, row.source) for row in source.rows) if isinstance(source, Slices) else (source,)
    yield from (route.connector for flow in declarations.flows for route in flow.routes)


def _package(binding: Binding) -> Item:
    """A connector package as the catalog lists it: its name, version, display name, capabilities, streams and operations."""
    package = binding.package
    return {
        "name": package.name,
        "version": binding.version,
        "display_name": package.display_name,
        "capabilities": package.capabilities.as_json(),
        "streams": [stream.as_json() for stream in package.streams],
        "operations": [operation.as_json() for operation in package.operations],
    }


def _connector_packages(declarations: Declarations) -> list[Item]:
    """Each connector package the declarations bind, once, in the order they first use it."""
    used: dict[str, Binding] = {}
    for connector in _connectors(declarations):
        if connector.binding is not None:
            used.setdefault(connector.binding.package.name, connector.binding)
    return [_package(binding) for binding in used.values()]


def catalog_definitions(declarations: Declarations, *, package: str, version: str) -> Item:
    """The package version's definitions, as the catalog's file holds them.

    Raises `FlowCodeError` for a package or connection name the catalog cannot take, and for code
    the catalog refuses, such as two datasets sharing a webhook secret.
    """
    if not _PACKAGE.fullmatch(package):
        raise FlowCodeError(
            "bad-package-name",
            f"package {package!r}",
            f"{package!r} cannot name a package",
            "A package name is a letter, then up to 63 of a-z, 0-9 and -, such as shop-flows.",
        )

    def full(local: str) -> str:
        return f"{package}.{local}"

    flows = [_flow(full, flow) for flow in declarations.flows]
    routes = [_route(full, flow, route) for flow in declarations.flows for route in flow.routes]
    datasets = [_dataset(full, dataset) for dataset in declarations.datasets]
    _refuse_shared_webhooks(declarations.datasets)
    definitions: Item = {"package": package, "version": version, "flows": flows, "datasets": datasets, "routes": routes}
    if packages := _connector_packages(declarations):
        definitions["connector_packages"] = packages
    return definitions


def write_catalog(path: str | Path, declarations: Declarations, *, package: str, version: str) -> None:
    """Writes the package version's definitions file to `path`, as UTF-8 JSON.

    Raises `FlowCodeError` for a package or connection name the catalog cannot take.
    """
    definitions = catalog_definitions(declarations, package=package, version=version)
    Path(path).write_text(json.dumps(definitions, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
