"""The check's findings about what the package declares, read without running a flow (design decision 5).

Settings: each connector's settings class resolved with the project's values (`fcon.toml`),
secrets given placeholder values so none is read; a setting with no value anywhere is a warning,
since each environment may give it. Then what the declarations alone cannot refuse: one name
used by two kinds, parent routes the parent dataset does not have and cycles of parents,
personal fields against the shape, an approval rule about a number on a field that is none, a dataset two flows share, change-stamp reads, full
reads that delete unasked, deletes a destination skips. Issues 50 and 51 left the parent route and personal field checks here.
"""

from fcon_cli.problems import Level
from fcon_cli.project.findings import Finding
from fcon_cli.project.layout import PROJECT_FILE, Table
from fcon_sdk import (
    Cursor,
    Dataset,
    Declarations,
    Destination,
    Flow,
    FlowCodeError,
    Full,
    Partition,
    Route,
    Secret,
    Source,
)
from fcon_sdk.core.gate import Moves, OutOfBounds
from fcon_sdk.core.gate_policy import policy_in_force
from fcon_sdk.core.shape import FieldKind, said_kind


def connectors(declared: Declarations) -> dict[str, Source | Destination]:
    """Each dataset's source and each route's destination, by the dataset's or route's name.

    A dataset read from a table gives its first row's source: no settings per row reach a worker yet (#94).
    """
    found: dict[str, Source | Destination] = {dataset.name: dataset.first_source for dataset in declared.datasets}
    found |= {route.local_name: route.connector for route in declared.routes}
    return found


def secret_names(connector: Source | Destination) -> set[str]:
    """The names of the secrets the connector's settings declare."""
    settings = connector.settings
    fields = settings.setting_fields if settings is not None else ()
    return {each.default.name for each in fields if isinstance(each.default, Secret)}


def _settings_finding(name: str, connector: Source | Destination, values: Table) -> Finding | None:
    """What is wrong with the project's values for one connector's settings, if anything."""
    settings = connector.settings
    if settings is None:
        if not values:
            return None
        return Finding(
            Level.ERROR,
            "connector-without-settings",
            f"{PROJECT_FILE} [settings.{name}]",
            f"{PROJECT_FILE} sets values for {name}, and its connector {type(connector).__name__} has no settings",
            f"Remove [settings.{name}] from {PROJECT_FILE}.",
        )
    try:
        settings.resolve(project=values, secrets=dict.fromkeys(secret_names(connector), ""))
    except FlowCodeError as err:
        level = Level.WARNING if err.code == "setting-without-value" else Level.ERROR
        return Finding.of(err, level)
    return None


def settings_findings(declared: Declarations, tables: dict[str, Table]) -> list[Finding]:
    """The project's settings against each connector's declared settings, and settings for names the package lacks."""
    known = connectors(declared)
    findings = [
        Finding(
            Level.ERROR,
            "settings-for-unknown-name",
            f"{PROJECT_FILE} [settings.{name}]",
            f"{PROJECT_FILE} sets values for {name}, and the package has no dataset or route {name}",
            f"Use the name of one of its datasets or routes ({', '.join(known) or 'none yet'}), or remove the table.",
        )
        for name in tables
        if name not in known
    ]
    for name, connector in known.items():
        if (finding := _settings_finding(name, connector, tables.get(name, {}))) is not None:
            findings.append(finding)
    return findings


def shared_name_findings(declared: Declarations) -> list[Finding]:
    """One name declared as two kinds (a flow and a dataset): the catalog keeps one kind per name."""
    kinds: dict[str, list[str]] = {}
    for kind, names in (
        ("flow", [flow.name for flow in declared.flows]),
        ("dataset", [dataset.name for dataset in declared.datasets]),
        ("route", [route.local_name for route in declared.routes]),
    ):
        for name in names:
            kinds.setdefault(name, []).append(kind)
    return [
        Finding(
            Level.ERROR,
            "name-used-twice",
            f"{found[0]} {name}",
            f"the name {name} is both a {found[0]} and a {found[1]}, and the catalog keeps one kind per name",
            "Give one of them another name.",
        )
        for name, found in kinds.items()
        if len(found) > 1
    ]


def _routes_of(declared: Declarations, dataset: Dataset) -> list[str]:
    """The names of the routes the package's flows send `dataset` to."""
    return [route.local_name for flow in declared.flows if flow.dataset is dataset for route in flow.routes]


def _parent_cycle(route: Route, parents: dict[str, str]) -> bool:
    """Whether following parents from `route` comes back to it."""
    seen: set[str] = set()
    at = parents.get(route.local_name)
    while at is not None and at not in seen:
        if at == route.local_name:
            return True
        seen.add(at)
        at = parents.get(at)
    return False


def parent_findings(declared: Declarations) -> list[Finding]:
    """Parent routes the parent dataset is not sent to, and routes whose parents lead back to them."""
    findings: list[Finding] = []
    parents = {route.local_name: route.parent.route for route in declared.routes if route.parent is not None}
    for route in declared.routes:
        parent = route.parent
        if parent is None:
            continue
        known = _routes_of(declared, parent.dataset)
        if parent.route not in known:
            findings.append(
                Finding(
                    Level.ERROR,
                    "no-such-parent-route",
                    f"route {route.local_name}",
                    f"the parent route {parent.route} is not a route of the dataset {parent.dataset.name}",
                    f"Name one of its routes: {', '.join(known)}."
                    if known
                    else f"Send {parent.dataset.name} to the parent's destination in a flow of the package.",
                )
            )
        elif _parent_cycle(route, parents):
            findings.append(
                Finding(
                    Level.ERROR,
                    "parent-cycle",
                    f"route {route.local_name}",
                    f"the parents of the route {route.local_name} lead back to it, so none could ever go first",
                    "Remove the parent from one route of the cycle.",
                )
            )
    return findings


def personal_findings(dataset: Dataset) -> list[Finding]:
    """Personal fields and the person key a declared shape lacks; personal fields with no person key."""
    where = f"dataset {dataset.name}"
    findings: list[Finding] = []
    shape = dataset.declared_shape
    if shape is not None:
        fields = {each.name for each in shape}
        for name in [*dataset.personal, *([dataset.person_key] if dataset.person_key else [])]:
            if name not in fields:
                findings.append(
                    Finding(
                        Level.ERROR,
                        "personal-not-in-shape",
                        where,
                        f"the personal field {name} is not in the dataset's shape",
                        f"Add {name} to the shape, or correct the name.",
                    )
                )
    if dataset.personal and dataset.person_key is None:
        findings.append(
            Finding(
                Level.WARNING,
                "personal-without-person-key",
                where,
                "the dataset names personal fields but not the field that identifies the person",
                'Give person_key="<field>", so the person\'s data can be erased.',
            )
        )
    return findings


_NUMBERS = ("integer", "number", "decimal")  # a shape's kinds that are numbers


def _rule_findings_of(flow: Flow, route: Route) -> list[Finding]:
    """The route's rules about a number on a field its dataset's shape says is none.

    A route with transforms may send the field as something else than the shape says, so its rules pass.
    """
    if route.transforms or route.table_transforms:
        return []
    others: dict[str, FieldKind] = {
        each.name: each.kind for each in flow.dataset.declared_shape or () if each.kind not in _NUMBERS
    }
    rules = policy_in_force(route.approval_settings, {}, route.approval_required).rules
    return [
        Finding(
            Level.ERROR,
            "rule-not-on-a-number",
            f"route {route.local_name}",
            f'the rule {name}, "{each.rule}", is about a number, and {each.rule.field} is {said_kind(others[each.rule.field])}',
            f"Name a field that is a number, or hold any change of it: {each.rule.field} changes.",
        )
        for name, each in rules.items()
        if isinstance(each.rule, Moves | OutOfBounds) and each.rule.field in others
    ]


def rule_findings(declared: Declarations) -> list[Finding]:
    """The approval rules about a number on a field that is none."""
    return [finding for flow in declared.flows for route in flow.routes for finding in _rule_findings_of(flow, route)]


def _misses_deletes(dataset: Dataset, change: Cursor) -> Finding:
    """What a read by change stamp warns of: what its source says of deletes itself, else that it cannot see one."""
    note = dataset.first_source.deletes_note
    if note is not None:
        return Finding(Level.WARNING, note.code, f"dataset {dataset.name}", note.message, note.fix)
    return Finding(
        Level.WARNING,
        "cursor-misses-deletes",
        f"dataset {dataset.name}",
        f"a read by {change.field} cannot see a record deleted at the source",
        "If records are deleted at the source, have the source report them as Deleted(key), or read complete with Full().",
    )


def _deletes_unasked(dataset: Dataset) -> list[Finding]:
    """An error for a `Full()` read of a source whose `deletes_note` says missing is not deleted: it deletes unasked.

    A delete is checked at the source first (AGENTS.md, convention 21).
    """
    table = dataset.table
    slices = [None] if table is None else [Partition({table.field: row.name}) for row in table.rows]
    if not isinstance(dataset.change, Full) or all(dataset.source_of(each).deletes_note is None for each in slices):
        return []
    return [
        Finding(
            Level.ERROR,
            "full-deletes-unasked",
            f"dataset {dataset.name}",
            f"the dataset {dataset.name} is read with Full(), which deletes a record the read leaves out without "
            "asking the source, and its source says that a missing record is not a deleted one",
            "Leave change= out, so that the connector's own way is used, or give Cursor(...): a missing record is then kept.",
        )
    ]


def dataset_findings(declared: Declarations) -> list[Finding]:
    """For each dataset: its personal fields, two flows sending it, and a read that misses deletes or deletes unasked."""
    findings: list[Finding] = []
    for dataset in declared.datasets:
        findings += personal_findings(dataset)
        flows = [flow.name for flow in declared.flows if flow.dataset is dataset]
        if len(flows) > 1:
            findings.append(
                Finding(
                    Level.WARNING,
                    "dataset-shared",
                    f"dataset {dataset.name}",
                    f"the flows {' and '.join(flows)} both send the dataset {dataset.name}",
                    "Send it from one flow, with a route for each destination.",
                )
            )
        if isinstance(dataset.change, Cursor):
            findings.append(_misses_deletes(dataset, dataset.change))
        findings += _deletes_unasked(dataset)
    return findings


def delete_findings(declared: Declarations) -> list[Finding]:
    """A note for each route whose destination skips deletes or applies them as soft deletes."""
    return [
        Finding(
            Level.INFO,
            "deletes-not-applied",
            f"route {route.local_name}",
            f"the destination {route.local_name} {'skips deletes' if route.connector.deletes == 'skip' else 'keeps deleted records, marked as deleted'}",
            "Nothing to do, if that is what the destination should do.",
        )
        for route in declared.routes
        if route.connector.deletes != "apply"
    ]


def declared_findings(declared: Declarations, tables: dict[str, Table]) -> list[Finding]:
    """Every finding about the declarations and the project's settings for them."""
    return [
        *shared_name_findings(declared),
        *settings_findings(declared, tables),
        *parent_findings(declared),
        *rule_findings(declared),
        *dataset_findings(declared),
        *delete_findings(declared),
    ]
