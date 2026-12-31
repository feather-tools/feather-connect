"""The `fcon data` commands: `read`, `versions` and `record` (stored-versions, design decision 12).

A developer's tool until the connector kit and the data pages exist: `read` reads a JSON-lines file into a dataset
as one read, `versions` lists the dataset's slices and their versions, `record` follows one record. They act as
`system:fcon-data` in the request's tenant (`default` until M2) and find the dataset by its full name among the
catalog's datasets. Every refusal is a problem through the error helper.

`read` is refused for a dataset any flow in the code reads, on a schedule, by events or run by hand: a command must
never share a dataset with a task (newest-version-wins, design decision 6). It is checked at the command's start, and
again before its seal, in case a switch added such a flow meanwhile.

Until the catalog holds a dataset's key and scheme (the connector kit will write them), `read` keeps the ones it is
given (`--key`, `--by`, `--time-zone`) in the labels of each slice it reads, and `versions` and `record` take them
from there.
"""

import io
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO, cast
from uuid import UUID

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import open_store
from fcon_cli.settings import DatabaseSettings
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import Scheme, Values, slice_values
from fcon_server.catalog.recording import hold_catalog
from fcon_server.data.listing import record_now, slices_with_versions, version_records
from fcon_server.data.partitions import ensure_partition, parse_scheme, parse_slice
from fcon_server.data.reading import Read, start_read
from fcon_server.data.sealing import SliceResult
from fcon_server.data.snapshot import SnapshotError, record_as_of
from fcon_server.data.versions import Counts, Dataset, EmptySliceError, ReadInProgressError
from fcon_server.delivery.routes import dataset_of
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.tenant import request_tenant

ACTOR = "system:fcon-data"
KEY_LABEL = "fcon:key"  # the labels a read keeps on its slices, until the catalog holds them
BY_LABEL = "fcon:by"
TIME_ZONE_LABEL = "fcon:time_zone"

type Record = dict[str, Any]


@dataclass(frozen=True)
class ReadOptions:
    """What `fcon data read` was asked: the dataset, the file, the key, the scheme and the kind of read."""

    dataset: str
    file: Path
    key: str
    by: str = ""
    time_zone: str = "UTC"
    fields: tuple[str, ...] | None = None
    slices: tuple[str, ...] = ()
    complete: bool = False
    allow_empty: bool = False


def printable(out: TextIO) -> None:
    """Make `out` print what its encoding cannot (a slice name's "·") as "?" rather than fail."""
    if isinstance(out, io.TextIOWrapper):
        out.reconfigure(errors="replace")


def _context() -> Context:
    """The command line's context: `system:fcon-data` in the request's tenant."""
    return Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"cli-{new_id()}")


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_DATASET = """
    SELECT id FROM fcon.catalog_entry
    WHERE tenant_id = %(tenant_id)s AND kind = 'dataset' AND name = %(name)s
"""


@dataclass(frozen=True)
class _Name:
    """A catalog entry's name."""

    name: str


# The first flow in the code that reads the dataset, at the version its entry is on.
_FLOW_READING = """
    SELECT flow.name FROM fcon.catalog_entry AS flow
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = flow.tenant_id AND definition.package_version_id = flow.package_version_id
            AND definition.entry_id = flow.id
    JOIN fcon.catalog_entry AS dataset
        ON dataset.tenant_id = flow.tenant_id AND dataset.kind = 'dataset'
            AND dataset.name = definition.definition ->> 'dataset'
    WHERE flow.tenant_id = %(tenant_id)s AND definition.tenant_id = %(tenant_id)s AND dataset.tenant_id = %(tenant_id)s
        AND flow.kind = 'flow' AND flow.is_in_code AND dataset.id = %(dataset_id)s
    ORDER BY flow.name
    LIMIT 1
"""


_PACKAGE = "SELECT package AS name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(dataset_id)s"


def _refuse_in(tx: Transaction, dataset_id: UUID, name: str) -> None:
    """Raises ProblemError, naming the flow, when a flow in the code reads the dataset."""
    found = tx.fetch_one(_Name, _FLOW_READING, {"dataset_id": dataset_id})
    if found is not None:
        raise ProblemError(problems.read_by_a_flow(found.name, name))


def _refuse_if_a_flow_reads(store: Store, context: Context, dataset_id: UUID, name: str) -> None:
    """Raises ProblemError, naming the flow, when a flow in the code reads the dataset: the check at the start."""
    with store.transaction(context) as tx:
        _refuse_in(tx, dataset_id, name)


def _refuse_at_seal(tx: Transaction, dataset_id: UUID, name: str) -> None:
    """The check in each seal's transaction, under the dataset's package's lock: no switch adds a flow till it commits."""
    package = tx.fetch_one(_Name, _PACKAGE, {"dataset_id": dataset_id})
    assert package is not None  # noqa: S101 - the dataset was found in the catalog, and entries stay
    hold_catalog(tx, package.name)
    _refuse_in(tx, dataset_id, name)


def _dataset_id(store: Store, context: Context, name: str) -> UUID:
    """The id of the catalog's dataset of that full name; raises ProblemError when there is none."""
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Id, _DATASET, {"name": name})
    if found is None:
        raise ProblemError(problems.no_such_dataset(name))
    return found.id


# -- fcon data read ---------------------------------------------------------


def _record(path: Path, number: int, line: str) -> Record:
    """The record on one line of the file; a number with a fraction is kept as a Decimal, so 12.00 stays 12.00."""
    try:
        record = json.loads(line, parse_float=Decimal)
    except ValueError:
        record = None
    if not isinstance(record, dict):
        raise ProblemError(problems.line_not_an_object(str(path), number))
    return cast(Record, record)


def read_records(path: Path) -> list[tuple[int, Record]]:
    """The file's records, each with its line number; blank lines are skipped.

    Raises ProblemError when the file cannot be read or a line is not a JSON object.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ProblemError(problems.file_unreadable(str(path), getattr(err, "strerror", None) or str(err))) from None
    lines = enumerate(text.splitlines(), start=1)
    return [(number, _record(path, number, line)) for number, line in lines if line.strip()]


def _read_slices(scheme: Scheme, options: ReadOptions) -> list[Values] | None:
    """The slices a complete read covers, from `--slice`; None for a read of changes only."""
    if options.complete != bool(options.slices):
        raise ProblemError(problems.complete_needs_slices() if options.complete else problems.slices_need_complete())
    if not options.complete:
        return None
    try:
        return [parse_slice(scheme, text) for text in options.slices]
    except ValueError as err:
        raise ProblemError(problems.option_not_readable(str(err))) from None


def _scheme(options: ReadOptions) -> Scheme:
    """The scheme `--by` and `--time-zone` name; raises ProblemError when one cannot be read."""
    try:
        return parse_scheme(options.by, options.time_zone)
    except ValueError as err:
        raise ProblemError(problems.option_not_readable(str(err))) from None


def _values_of(dataset: Dataset, path: Path, records: Sequence[tuple[int, Record]]) -> list[Values]:
    """The slice values of each record; raises ProblemError naming the line of one without its key or fields."""
    values: list[Values] = []
    for number, record in records:
        try:
            values.append(slice_values(dataset.scheme, record, record_key(record, dataset.key_field)))
        except ValueError as err:
            raise ProblemError(problems.record_not_readable(str(path), number, str(err))) from None
    return values


def _keep_scheme(tx: Transaction, dataset: Dataset, options: ReadOptions, slices: Sequence[Values]) -> None:
    """Keep the read's key and scheme in the labels of every slice it reads (see the module's description)."""
    labels = {KEY_LABEL: options.key, BY_LABEL: options.by, TIME_ZONE_LABEL: options.time_zone}
    for values in {json.dumps(values, sort_keys=True, default=str): values for values in slices}.values():
        ensure_partition(tx, dataset.id, dataset.scheme, values, labels)


def _seal(read: Read) -> list[SliceResult]:
    """Seal the read; a complete read that would empty a slice it may not is said as a problem (the caller cleans up)."""
    try:
        return read.seal()
    except EmptySliceError as err:
        raise ProblemError(problems.slice_would_be_emptied(err.slice_name, held_elsewhere=err.held_elsewhere)) from None


def _kind(kind: str) -> str:
    """A version's kind as a person reads it: "complete", "changes only", "starting"."""
    return kind.replace("_", " ")


def _counts_text(counts: Counts) -> str:
    """A version's counts: "3 read, 0 added, 1 changed, 0 deleted, 2 unchanged"."""
    return (
        f"{counts.records_read} read, {counts.added} added, {counts.changed} changed, {counts.deleted} deleted,"
        f" {counts.unchanged} unchanged"
    )


def sealed_line(result: SliceResult) -> str:
    """What a seal did to one slice, in one line: its version sealed, or nothing changed."""
    counts = result.counts
    if result.number is None:
        return (
            f'nothing changed in "{result.name}": {counts.records_read} read, {counts.unchanged} unchanged;'
            " no version stored"
        )
    return (
        f'sealed version {result.number} of "{result.name}" (commit {result.commit_number}, {_kind(result.kind)}):'
        f" {_counts_text(result.counts)}"
    )


def read(settings: DatabaseSettings, options: ReadOptions, out: TextIO) -> None:
    """Read the file's records into the dataset as one read, and say on `out` what it did to each slice.

    Raises ProblemError for an unknown dataset, an option or line it cannot read, a slice read already, or a
    complete read that would empty a slice.
    """
    scheme = _scheme(options)
    complete = _read_slices(scheme, options)
    records = read_records(options.file)
    store, context = open_store(settings), _context()
    dataset_id = _dataset_id(store, context, options.dataset)
    _refuse_if_a_flow_reads(store, context, dataset_id, options.dataset)
    _check_kept(store, context, options, Dataset(dataset_id, options.key, scheme))
    dataset = Dataset(dataset_id, options.key, scheme, options.fields, options.allow_empty)
    values = _values_of(dataset, options.file, records)
    with store.transaction(context) as tx:
        _keep_scheme(tx, dataset, options, [*values, *(complete or [])])
    try:
        # each seal, part way or last, checks again that no flow came to read the dataset meanwhile, as by a switch
        started = start_read(
            store, context, dataset, complete, seal_fence=lambda tx: _refuse_at_seal(tx, dataset_id, options.dataset)
        )
    except ReadInProgressError as err:
        raise ProblemError(problems.slice_read_already(err.slice_name, err.version_id)) from None
    try:
        started.add(record for _, record in records)
        if complete is not None:  # the file is the whole source: what it lacks is not there
            started.delete_missing()
        results = _seal(started)
    except ReadInProgressError as err:
        started.clean_up()
        raise ProblemError(problems.slice_read_already(err.slice_name, err.version_id)) from None
    except Exception:
        started.clean_up()  # a failed read leaves no open version for the lease to end
        raise
    for result in results:
        print(sealed_line(result), file=out)


# -- the dataset as a read kept it -------------------------------------------


@dataclass(frozen=True)
class _Labels:
    """A slice's labels."""

    labels: dict[str, str]


_ANY_SLICE = """
    SELECT id FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s LIMIT 1
"""

_KEPT = """
    SELECT labels FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
      AND labels ? 'fcon:key'
    ORDER BY updated_at DESC LIMIT 1
"""


def _kept_labels(store: Store, context: Context, dataset_id: UUID) -> dict[str, str] | None:
    """The labels of the dataset's last-updated slice that keeps a key and scheme; None when no slice exists."""
    with store.transaction(context) as tx:
        if tx.fetch_one(_Id, _ANY_SLICE, {"dataset_id": dataset_id}) is None:
            return None
        found = tx.fetch_one(_Labels, _KEPT, {"dataset_id": dataset_id})
    return {} if found is None else found.labels


def _dataset_from(name: str, dataset_id: UUID, labels: dict[str, str]) -> Dataset:
    """The dataset under the key and scheme its slices keep; raises ProblemError when they are missing or unreadable."""
    if KEY_LABEL not in labels:
        raise ProblemError(problems.no_kept_scheme(name))
    try:
        scheme = parse_scheme(labels.get(BY_LABEL, ""), labels.get(TIME_ZONE_LABEL, "UTC"))
    except ValueError as err:
        raise ProblemError(problems.kept_scheme_unreadable(name, str(err))) from None
    return Dataset(dataset_id, labels[KEY_LABEL], scheme)


@dataclass(frozen=True)
class _Definition:
    """A dataset's current definition in the catalog."""

    definition: dict[str, Any]


_DEFINITION = """
    SELECT d.definition FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.id = %(id)s
"""


def _defined_dataset(store: Store, context: Context, dataset_id: UUID) -> Dataset | None:
    """The dataset as its catalog definition gives it, as a worker reads it; None when it names no single key."""
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Definition, _DEFINITION, {"id": dataset_id})
        if found is None or not isinstance(found.definition.get("key"), str):
            return None
        return dataset_of(tx, dataset_id)


def _kept_dataset(store: Store, context: Context, name: str) -> Dataset | None:
    """The dataset with the key and scheme its last read kept; None when nothing has been read into it.

    A dataset only workers read keeps none: its catalog definition gives them (route-transforms,
    whose versions read on workers are shown). Raises ProblemError when neither gives a key and
    scheme, or when the one kept cannot be read.
    """
    dataset_id = _dataset_id(store, context, name)
    labels = _kept_labels(store, context, dataset_id)
    if labels is None:
        return None
    if KEY_LABEL not in labels and (defined := _defined_dataset(store, context, dataset_id)) is not None:
        return defined
    return _dataset_from(name, dataset_id, labels)


def _options_text(key: str, by: str, time_zone: str) -> str:
    """The options a read is run with, as typed: `--key order_id --by "shop,day:ordered_at" --time-zone UTC`."""
    return f'--key {key} --by "{by}" --time-zone {time_zone}'


def _check_kept(store: Store, context: Context, options: ReadOptions, given: Dataset) -> None:
    """Refuse a read whose key or scheme differs from the one the dataset's slices keep, naming both."""
    labels = _kept_labels(store, context, given.id)
    if not labels:
        return
    kept = _dataset_from(options.dataset, given.id, labels)
    if (kept.key_field, kept.scheme) != (given.key_field, given.scheme):
        kept_text = _options_text(labels[KEY_LABEL], labels.get(BY_LABEL, ""), labels.get(TIME_ZONE_LABEL, "UTC"))
        given_text = _options_text(options.key, options.by, options.time_zone)
        raise ProblemError(problems.scheme_differs(options.dataset, kept_text, given_text))


# -- fcon data versions -------------------------------------------------------


def _version_text(number: int | None) -> str:
    """A looked-up dataset's version as a line names it: its number, or none before its first."""
    return "no version" if number is None else f"version {number}"


def versions(settings: DatabaseSettings, name: str, out: TextIO, *, with_records: bool = False) -> None:
    """Print on `out` each slice of the dataset by name, then a line per stored version, its records under it.

    With the records, each dataset the version's read looked up comes first, as of the version and
    commit it was pinned at (route-transforms, decision 4).

    Raises ProblemError when the catalog has no dataset of that name.
    """
    store, context = open_store(settings), _context()
    dataset = _kept_dataset(store, context, name)
    if dataset is None:
        print(f"no slices yet: nothing has been read into {name}.", file=out)
        return
    for shown in slices_with_versions(store, context, dataset):
        print(shown.name, file=out)
        if not shown.versions:
            print("  no versions", file=out)
        for version in shown.versions:
            print(
                f"  version {version.number}  commit {version.commit_number}  {_kind(version.kind)}"
                f"  {_counts_text(version.counts)}",
                file=out,
            )
            if with_records:
                for pin in version.lookups:
                    print(
                        f"    looked up {pin.dataset} as of {_version_text(pin.version)} (commit {pin.commit})",
                        file=out,
                    )
                _record_lines(store, context, dataset, version.id, out)


def _record_lines(store: Store, context: Context, dataset: Dataset, version_id: UUID, out: TextIO) -> None:
    """Print on `out` a line per record of the version, or why they can't be shown: the version is lost (#267)."""
    try:
        records = version_records(store, context, dataset, version_id)
    except SnapshotError as err:
        print(f"    no records shown: {err}", file=out)
        return
    for record in records:
        print(f"    {record.key} {record.change}", file=out)


# -- fcon data record ---------------------------------------------------------


def _shown(value: object) -> str:
    """A field's value as a line shows it: text as it is, a decimal with its places, anything else as JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        return str(value)
    return json.dumps(value, default=str)


def _field_lines(fields: dict[str, Any]) -> list[str]:
    """A record's fields, one a line, sorted by name: "  amount: 12.00"."""
    return [f"  {name}: {_shown(fields[name])}" for name in sorted(fields)]


def _now_lines(store: Store, context: Context, dataset: Dataset, key: str) -> list[str] | None:
    """The record as it is now: its slice, last change, whether at the source, fields; None when never had.

    Raises ProblemError when the version that last changed it is lost.
    """
    try:
        found = record_now(store, context, dataset, key)
    except SnapshotError as err:
        raise ProblemError(problems.record_lost(key, str(err))) from None
    if found is None:
        return None
    return [
        f"record {found.key}",
        f"slice: {found.slice_name}",
        f"last changed by: version {found.version_number} (commit {found.commit_number})",
        f"at the source: {'present' if found.is_present else 'removed'}",
        *_field_lines(found.fields),
    ]


def _as_of_lines(store: Store, context: Context, dataset: Dataset, key: str, commit: int) -> list[str]:
    """The record as it was at the commit: its slice then and its fields, or that it was not there.

    Raises ProblemError when the dataset cannot be read exactly as of that commit.
    """
    try:
        found = record_as_of(store, context, dataset, key, commit)
    except SnapshotError as err:
        raise ProblemError(problems.record_not_kept(key, commit, str(err))) from None
    if found is None:
        return [f"record {key}", f"not in the dataset as of commit {commit}"]
    return [f"record {key}", f"as of commit {commit}", f"slice: {found.slice_name}", *_field_lines(found.fields)]


def record(settings: DatabaseSettings, name: str, key: str, out: TextIO, as_of: int | None = None) -> None:
    """Print on `out` the record of that key as it is now, or as it was at the commit `as_of`.

    Raises ProblemError when the catalog has no such dataset, the dataset never had the key, or it cannot be
    read exactly as of that commit.
    """
    store, context = open_store(settings), _context()
    dataset = _kept_dataset(store, context, name)
    lines = None
    if dataset is not None:
        lines = (
            _now_lines(store, context, dataset, key)
            if as_of is None
            else _as_of_lines(store, context, dataset, key, as_of)
        )
    if lines is None:
        raise ProblemError(problems.no_such_record(name, key))
    for line in lines:
        print(line, file=out)
