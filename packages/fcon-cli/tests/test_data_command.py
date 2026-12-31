"""Tests of `fcon data read`, `fcon data versions` and `fcon data record` (stored-versions, design decision 12).

Each test has an upgraded database of its own, named by FCON_DATABASE_URL, with one dataset of orders in the catalog
(recorded through the catalog's own code). Every refusal goes through the error helper, exit code 2.
"""

import io
import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from fcon_cli.data import printable
from fcon_cli.main import main
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record, record_definitions
from fcon_server.data.partitions import parse_scheme
from fcon_server.data.reading import BLOCK_SIZE, ReadSettings, start_read
from fcon_server.data.versions import Dataset
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

type Fence = Callable[[Transaction], object]  # the command's check before each seal

DATASET = "shop-flows.orders"
BY_SHOP_AND_DAY = ("--key", "order_id", "--by", "shop,day:ordered_at")
RECORDING = Context(tenant_id="default", actor="system:test", request_id="test")
SHOP_12_ON_18_OCT = "Shop 12 · 18 Oct 2026"
SHOP_12_SLICE = "shop=12,day=2026-10-18"


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own holding the dataset `DATASET`, named by FCON_DATABASE_URL; no .env."""
    upgrade(empty_database_url, SystemClock())
    package = DATASET.rpartition(".")[0]
    definitions = read_definitions(
        {"package": package, "version": "1.0", "datasets": [{"name": DATASET, "key": ["order_id"]}]}
    )
    store = Store(OneConnectionEach(empty_database_url, "test"), SystemClock(), new_id)
    record(
        store, Caller(Context(tenant_id="default", actor="system:test", request_id="test"), Role.OPERATOR), definitions
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    yield empty_database_url


def an_order(order_id: int, amount: str = "10.00", day: str = "2026-10-18") -> str:
    """One order as a JSON line; the amount written as given, so 10.00 keeps its places."""
    return f'{{"order_id": {order_id}, "shop": 12, "ordered_at": "{day}T09:30:00Z", "amount": {amount}}}'


def a_file(tmp_path: Path, *lines: str) -> str:
    """A JSON-lines file holding `lines`, one a line."""
    path = tmp_path / f"orders-{len(list(tmp_path.iterdir()))}.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return str(path)


def fcon(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    """Runs `fcon` with `argv`; gives its exit code, stdout and stderr."""
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def read(capsys: pytest.CaptureFixture[str], tmp_path: Path, *lines: str, extra: tuple[str, ...] = ()) -> str:
    """`fcon data read` of `lines` into the dataset by shop and day, which must end well; gives its output."""
    code, out, err = fcon(capsys, "data", "read", DATASET, a_file(tmp_path, *lines), *BY_SHOP_AND_DAY, *extra)
    assert code == 0, err
    return out


# -- fcon data read ---------------------------------------------------------


def test_a_first_read_says_its_version_was_sealed(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    out = read(capsys, tmp_path, an_order(1001), an_order(1002), an_order(1003))

    assert out.splitlines() == [
        (
            f'sealed version 1 of "{SHOP_12_ON_18_OCT}" (commit 1, changes only):'
            " 3 read, 3 added, 0 changed, 0 deleted, 0 unchanged"
        )
    ]


# -- fcon data versions -----------------------------------------------------


def test_versions_lists_each_slice_with_its_versions(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    read(capsys, tmp_path, an_order(1001), an_order(1002))
    read(capsys, tmp_path, an_order(1001), an_order(1002, amount="11.00"))

    code, out, _ = fcon(capsys, "data", "versions", DATASET)

    assert (code, out.splitlines()) == (
        0,
        [
            SHOP_12_ON_18_OCT,
            "  version 1  commit 1  changes only  2 read, 2 added, 0 changed, 0 deleted, 0 unchanged",
            "  version 2  commit 2  changes only  2 read, 0 added, 1 changed, 0 deleted, 1 unchanged",
        ],
    )


def test_versions_with_records_lists_what_each_version_changed(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001), an_order(1002))
    read(capsys, tmp_path, an_order(1001), an_order(1002, amount="11.00"))

    _, out, _ = fcon(capsys, "data", "versions", DATASET, "--records")

    assert [line for line in out.splitlines() if line.startswith("    ")] == [
        "    1001 added",
        "    1002 added",
        "    1002 changed",
    ]


def remove_stored_records(database: str) -> None:
    """Every version's stored records gone, as a restore that left them out leaves them (#267)."""
    with psycopg.connect(database) as connection:
        connection.execute("DELETE FROM fcon.record_block")


def test_versions_with_records_says_a_version_whose_records_are_gone_is_lost(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    remove_stored_records(database)

    _, out, _ = fcon(capsys, "data", "versions", DATASET, "--records")

    [line] = [line for line in out.splitlines() if line.startswith("    ")]
    assert line.startswith("    no records shown: version 1 (commit 1) is lost: its stored records are gone")


def test_a_record_whose_version_is_lost_is_refused_saying_what_to_do(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    remove_stored_records(database)

    code, _, err = fcon(capsys, "data", "record", DATASET, "1001")

    assert (code, "cannot show record 1001: version 1" in err, "Read the slice again in full" in err) == (2, True, True)


def test_versions_with_records_says_what_each_versions_read_looked_up_before_its_records(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    read(capsys, tmp_path, an_order(1001, amount="11.00"))
    with psycopg.connect(database) as connection:  # the second read's transforms looked up the orders at commit 1
        connection.execute(
            "INSERT INTO fcon.lookup_pin (tenant_id, id, read_id, dataset_id, commit_number, created_at, created_by,"
            " updated_at, updated_by, row_version)"
            " SELECT tenant_id, gen_random_uuid(), read_id, dataset_id, 1, now(), 'system:test', now(), 'system:test', 1"
            " FROM fcon.version WHERE number = 2"
        )

    _, out, _ = fcon(capsys, "data", "versions", DATASET, "--records")

    assert [line for line in out.splitlines() if line.startswith("    ")] == [
        "    1001 added",
        f"    looked up {DATASET} as of version 1 (commit 1)",
        "    1001 changed",
    ]


def test_a_dataset_looked_up_before_its_first_version_is_said_to_have_none(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    with psycopg.connect(database) as connection:  # the read's transforms looked up the orders before any commit
        connection.execute(
            "INSERT INTO fcon.lookup_pin (tenant_id, id, read_id, dataset_id, commit_number, created_at, created_by,"
            " updated_at, updated_by, row_version)"
            " SELECT tenant_id, gen_random_uuid(), read_id, dataset_id, 0, now(), 'system:test', now(), 'system:test', 1"
            " FROM fcon.version WHERE number = 1"
        )

    _, out, _ = fcon(capsys, "data", "versions", DATASET, "--records")

    assert f"    looked up {DATASET} as of no version (commit 0)" in out.splitlines()


def test_a_slice_whose_only_read_was_refused_has_no_versions(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    fcon(capsys, "data", "read", DATASET, a_file(tmp_path), *BY_SHOP_AND_DAY, "--complete", "--slice", SHOP_12_SLICE)

    _, out, _ = fcon(capsys, "data", "versions", DATASET)

    assert out.splitlines() == [SHOP_12_ON_18_OCT, "  no versions"]


def test_a_dataset_never_read_has_no_slices_yet(database: str, capsys: pytest.CaptureFixture[str]):
    _, out, _ = fcon(capsys, "data", "versions", DATASET)

    assert out.splitlines() == [f"no slices yet: nothing has been read into {DATASET}."]


# -- fcon data record -------------------------------------------------------


def test_following_a_record_shows_its_slice_its_last_change_and_its_fields(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001), an_order(1002))
    read(capsys, tmp_path, an_order(1002, amount="12.00"))

    code, out, _ = fcon(capsys, "data", "record", DATASET, "1002")

    assert (code, out.splitlines()) == (
        0,
        [
            "record 1002",
            f"slice: {SHOP_12_ON_18_OCT}",
            "last changed by: version 2 (commit 2)",
            "at the source: present",
            "  amount: 12.00",
            "  order_id: 1002",
            "  ordered_at: 2026-10-18T09:30:00Z",
            "  shop: 12",
        ],
    )


def test_a_record_a_complete_read_left_out_was_removed_at_the_source(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001), an_order(1002))
    read(capsys, tmp_path, an_order(1001), extra=("--complete", "--slice", SHOP_12_SLICE))

    _, out, _ = fcon(capsys, "data", "record", DATASET, "1002")

    assert "at the source: removed" in out.splitlines()


def test_a_key_the_dataset_never_had_is_refused(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    read(capsys, tmp_path, an_order(1001))

    code, _, err = fcon(capsys, "data", "record", DATASET, "1009")

    assert (code, err.splitlines()[0]) == (2, f"error: the dataset {DATASET} has no record 1009.")


def test_following_a_record_of_a_dataset_never_read_is_refused(database: str, capsys: pytest.CaptureFixture[str]):
    code, _, err = fcon(capsys, "data", "record", DATASET, "1001")

    assert (code, err.splitlines()[0]) == (2, f"error: the dataset {DATASET} has no record 1001.")


# -- what a read refuses ----------------------------------------------------


def first_error(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    """Runs `fcon` with `argv`; gives its exit code and the first line it said on stderr."""
    code, _, err = fcon(capsys, *argv)
    return code, err.splitlines()[0]


def test_a_dataset_the_catalog_does_not_have_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    refused = first_error(capsys, "data", "read", "shop-flows.returns", a_file(tmp_path, an_order(1001)), "--key", "id")

    assert refused == (2, "error: the catalog has no dataset shop-flows.returns.")


@pytest.mark.parametrize("line", ["[1, 2]", "{not json"], ids=["a-list", "not-json"])
def test_a_line_that_is_not_a_json_object_is_refused_by_its_number(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, line: str
):
    path = a_file(tmp_path, an_order(1001), "", line)

    refused = first_error(capsys, "data", "read", DATASET, path, *BY_SHOP_AND_DAY)

    assert refused == (2, f"error: line 3 of {path} is not a JSON object.")


def test_a_file_that_cannot_be_read_is_refused(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    missing = str(tmp_path / "missing.jsonl")

    code, message = first_error(capsys, "data", "read", DATASET, missing, *BY_SHOP_AND_DAY)

    assert (code, message.startswith(f"error: cannot read {missing}: ")) == (2, True)


def test_a_file_that_is_not_utf8_is_refused(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    path = tmp_path / "latin.jsonl"
    path.write_bytes('{"order_id": 1, "name": "Ç"}\n'.encode("latin-1"))

    code, message = first_error(capsys, "data", "read", DATASET, str(path), *BY_SHOP_AND_DAY)

    assert (code, message.startswith(f"error: cannot read {path}: ")) == (2, True)


def test_a_record_without_a_field_its_slice_comes_from_is_refused_by_its_line(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    path = a_file(tmp_path, an_order(1001), '{"order_id": 1002, "shop": 12}')

    code, message = first_error(capsys, "data", "read", DATASET, path, *BY_SHOP_AND_DAY)

    assert (code, message.startswith(f"error: line 2 of {path} cannot be read into the dataset: ")) == (2, True)


@pytest.mark.parametrize(
    "options",
    [("--by", "week:ordered_at"), ("--time-zone", "Mars/Olympus"), ("--slice", "shop=12", "--complete")],
    ids=["by", "time-zone", "slice"],
)
def test_an_option_that_cannot_be_read_is_refused_naming_it(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, options: tuple[str, ...]
):
    path = a_file(tmp_path, an_order(1001))

    code, message = first_error(capsys, "data", "read", DATASET, path, *BY_SHOP_AND_DAY, *options)

    assert (code, message.startswith(f"error: {options[0]}: ")) == (2, True)


def test_a_complete_read_needs_its_slices(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    refused = first_error(capsys, "data", "read", DATASET, a_file(tmp_path), *BY_SHOP_AND_DAY, "--complete")

    assert refused == (2, "error: --complete needs the slices it reads in full.")


def test_a_slice_needs_a_complete_read(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    path = a_file(tmp_path)

    refused = first_error(capsys, "data", "read", DATASET, path, *BY_SHOP_AND_DAY, "--slice", SHOP_12_SLICE)

    assert refused == (2, "error: --slice names a slice read in full, so it needs --complete.")


def test_an_empty_complete_read_is_refused_saying_it_would_empty_the_slice(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))

    refused = first_error(
        capsys, "data", "read", DATASET, a_file(tmp_path), *BY_SHOP_AND_DAY, "--complete", "--slice", SHOP_12_SLICE
    )

    assert refused == (
        2,
        (
            f'error: the read returned no records for the slice "{SHOP_12_ON_18_OCT}", which would empty it;'
            " nothing was stored."
        ),
    )


def test_a_refused_empty_read_leaves_the_slice_free_for_the_next(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    complete = ("--complete", "--slice", SHOP_12_SLICE)
    read(capsys, tmp_path, an_order(1001))
    fcon(capsys, "data", "read", DATASET, a_file(tmp_path), *BY_SHOP_AND_DAY, *complete)

    out = read(capsys, tmp_path, extra=(*complete, "--allow-empty"))

    assert out.startswith(f'sealed version 2 of "{SHOP_12_ON_18_OCT}" (commit 2, complete): 0 read, 0 added')


def test_a_read_that_changes_nothing_says_so(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    read(capsys, tmp_path, an_order(1001))

    out = read(capsys, tmp_path, an_order(1001))

    assert out.splitlines() == [f'nothing changed in "{SHOP_12_ON_18_OCT}": 1 read, 1 unchanged; no version stored']


def test_a_record_shows_a_decimal_with_its_places(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    read(capsys, tmp_path, an_order(1001, amount="12.50"))

    _, out, _ = fcon(capsys, "data", "record", DATASET, "1001")

    assert "  amount: 12.50" in out.splitlines()


def test_a_record_shows_a_value_that_is_not_text_as_json(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, '{"order_id": 1001, "shop": 12, "ordered_at": "2026-10-18T09:30:00Z", "paid": true}')

    _, out, _ = fcon(capsys, "data", "record", DATASET, "1001")

    assert "  paid: true" in out.splitlines()


def test_the_fingerprint_covers_only_the_fields_given(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    shape = ("--fields", "order_id,amount")
    read(capsys, tmp_path, an_order(1001), extra=shape)

    out = read(capsys, tmp_path, an_order(1001).replace("09:30", "10:45"), extra=shape)

    assert out.startswith("nothing changed")


# -- the console ------------------------------------------------------------


def test_a_console_that_cannot_print_a_slice_name_prints_a_stand_in():
    console = io.TextIOWrapper(io.BytesIO(), encoding="ascii")

    printable(console)
    console.write(SHOP_12_ON_18_OCT)
    console.flush()

    assert console.buffer.getvalue() == b"Shop 12 ? 18 Oct 2026"  # type: ignore[attr-defined]


# -- a slice read already ---------------------------------------------------


@pytest.fixture
def open_read(database: str) -> None:
    """Another read of the slice of shop 12 on 18 Oct 2026, open: as a worker leaves it mid-read."""
    with psycopg.connect(database) as connection:
        found = connection.execute("SELECT id FROM fcon.catalog_entry WHERE name = %s", (DATASET,)).fetchone()
    assert found is not None
    dataset_id: UUID = found[0]
    store = Store(OneConnectionEach(database, "test"), SystemClock(), new_id)
    context = Context(tenant_id="default", actor="system:test", request_id="test")
    dataset = Dataset(dataset_id, "order_id", parse_scheme("shop,day:ordered_at"))
    start_read(store, context, dataset).add([json.loads(an_order(1001))])


@pytest.mark.usefixtures("open_read")
@pytest.mark.parametrize("extra", [(), ("--complete", "--slice", SHOP_12_SLICE)], ids=["changes-only", "complete"])
def test_a_read_of_a_slice_read_already_is_refused_naming_it(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, extra: tuple[str, ...]
):
    path = a_file(tmp_path, an_order(1002))

    code, message = first_error(capsys, "data", "read", DATASET, path, *BY_SHOP_AND_DAY, *extra)

    assert (code, message.startswith(f'error: the slice "{SHOP_12_ON_18_OCT}" is being read already')) == (2, True)


@pytest.mark.usefixtures("open_read")
def test_a_read_refused_after_its_first_block_leaves_none_of_its_own_open(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    other_day = an_order(1003, day="2026-10-19")
    first_block = [an_order(order_id, day="2026-10-19") for order_id in range(1, BLOCK_SIZE + 1)]
    fcon(capsys, "data", "read", DATASET, a_file(tmp_path, *first_block, an_order(1002)), *BY_SHOP_AND_DAY)

    out = read(capsys, tmp_path, other_day)

    assert out.startswith('sealed version 1 of "Shop 12 · 19 Oct 2026"')


def test_versions_of_a_dataset_a_worker_read_are_listed_by_its_catalog_definition(
    database: str, capsys: pytest.CaptureFixture[str]
):
    by_shop_and_day = parse_scheme("shop,day:ordered_at")
    definition = {"key": "order_id", "partition": [vars(field) for field in by_shop_and_day.fields], "time_zone": "UTC"}
    with psycopg.connect(database) as connection:  # as the SDK writes it: one key and the scheme
        connection.execute("UPDATE fcon.catalog_definition SET definition = definition || %s", (Jsonb(definition),))
        found = connection.execute("SELECT id FROM fcon.catalog_entry WHERE name = %s", (DATASET,)).fetchone()
    assert found is not None
    store = Store(OneConnectionEach(database, "test"), SystemClock(), new_id)
    context = Context(tenant_id="default", actor="system:test", request_id="test")
    read_by_a_worker = start_read(store, context, Dataset(found[0], "order_id", by_shop_and_day))
    read_by_a_worker.add([json.loads(an_order(1001))])
    read_by_a_worker.seal()

    code, out, _ = fcon(capsys, "data", "versions", DATASET)

    assert (code, out.splitlines()[:1]) == (0, [SHOP_12_ON_18_OCT])


@pytest.mark.usefixtures("open_read")
def test_versions_of_a_dataset_not_read_with_fcon_data_is_refused(capsys: pytest.CaptureFixture[str]):
    code, message = first_error(capsys, "data", "versions", DATASET)

    assert (code, message) == (2, f"error: the dataset {DATASET} keeps no key or scheme from fcon data read.")


def test_a_kept_scheme_that_cannot_be_read_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    with psycopg.connect(database) as connection:
        connection.execute("""UPDATE fcon.partition SET labels = labels || '{"fcon:by": "week:ordered_at"}'""")

    code, message = first_error(capsys, "data", "versions", DATASET)

    assert (code, message.startswith(f"error: the scheme the dataset {DATASET} keeps cannot be read: ")) == (2, True)


def test_a_read_under_another_scheme_than_the_kept_one_is_refused_naming_both(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))

    refused = first_error(capsys, "data", "read", DATASET, a_file(tmp_path, an_order(1002)), "--key", "order_id")

    assert refused == (
        2,
        (
            f'error: the dataset {DATASET} is read with --key order_id --by "shop,day:ordered_at" --time-zone UTC,'
            ' not --key order_id --by "" --time-zone UTC.'
        ),
    )


def test_a_read_under_the_kept_scheme_spelt_otherwise_is_read(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))

    code, out, _ = fcon(
        capsys,
        "data",
        "read",
        DATASET,
        a_file(tmp_path, an_order(1002)),
        "--key",
        "order_id",
        "--by",
        "shop, day:ordered_at",
    )

    assert (code, out.startswith("sealed version 2")) == (0, True)


def test_a_read_that_fails_unexpectedly_leaves_its_slices_free_for_the_next(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    complete = ("--complete", "--slice", SHOP_12_SLICE)
    reserved = '{"order_id": 1001, "shop": 12, "ordered_at": "2026-10-18T09:30:00Z", "_fcon_note": "x"}'
    failed, _, _ = fcon(capsys, "data", "read", DATASET, a_file(tmp_path, reserved), *BY_SHOP_AND_DAY, *complete)

    code, out, _ = fcon(capsys, "data", "read", DATASET, a_file(tmp_path, an_order(1001)), *BY_SHOP_AND_DAY, *complete)

    assert (failed, code, out.startswith(f'sealed version 1 of "{SHOP_12_ON_18_OCT}"')) == (1, 0, True)


# -- fcon data record --as-of -----------------------------------------------


def test_a_record_as_of_a_commit_shows_its_fields_then(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001), an_order(1002))
    read(capsys, tmp_path, an_order(1002, amount="12.00"))

    code, out, _ = fcon(capsys, "data", "record", DATASET, "1002", "--as-of", "1")

    assert (code, out.splitlines()) == (
        0,
        [
            "record 1002",
            "as of commit 1",
            f"slice: {SHOP_12_ON_18_OCT}",
            "  amount: 10.00",
            "  order_id: 1002",
            "  ordered_at: 2026-10-18T09:30:00Z",
            "  shop: 12",
        ],
    )


def test_a_record_not_in_the_dataset_at_a_commit_says_so(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    read(capsys, tmp_path, an_order(1002))

    code, out, _ = fcon(capsys, "data", "record", DATASET, "1002", "--as-of", "1")

    assert (code, out.splitlines()) == (0, ["record 1002", "not in the dataset as of commit 1"])


def test_a_commit_the_dataset_has_not_reached_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))

    code, message = first_error(capsys, "data", "record", DATASET, "1001", "--as-of", "5")

    assert (code, message.startswith("error: cannot show record 1001 as of commit 5: ")) == (2, True)


def test_a_commit_whose_versions_are_no_longer_kept_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    read(capsys, tmp_path, an_order(1001))
    with psycopg.connect(database) as connection:
        connection.execute("DELETE FROM fcon.record_block")

    code, message = first_error(capsys, "data", "record", DATASET, "1001", "--as-of", "1")

    assert (code, message.startswith("error: cannot show record 1001 as of commit 1: ")) == (2, True)


def test_a_stream_that_is_not_a_console_prints_a_slice_name_as_it_is():
    stream = io.StringIO()

    printable(stream)
    stream.write(SHOP_12_ON_18_OCT)

    assert stream.getvalue() == SHOP_12_ON_18_OCT


def a_flow_over_the_orders(version: str = "2.0") -> PackageDefinitions:
    """shop-flows `version`, whose flow orders-sync reads the orders."""
    return read_definitions(
        {
            "package": "shop-flows",
            "version": version,
            "flows": [{"name": "shop-flows.orders-sync", "dataset": DATASET}],
            "datasets": [{"name": DATASET, "key": ["order_id"]}],
        }
    )


def a_flow_reads_the_orders(database_url: str, version: str = "2.0") -> None:
    """shop-flows `version` recorded, whose flow orders-sync reads the orders."""
    store = Store(OneConnectionEach(database_url, "test"), SystemClock(), new_id)
    record(store, Caller(RECORDING, Role.OPERATOR), a_flow_over_the_orders(version))


def kept_versions(database_url: str) -> list[str]:
    """The states of the versions of the tenant default that are open or sealed."""
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT state FROM fcon.version WHERE tenant_id = 'default' AND state IN ('open', 'sealed')"
        ).fetchall()
    return [row[0] for row in rows]


def kept_keys(database_url: str) -> list[str]:
    """The keys record state of the tenant default holds, of any dataset."""
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT key FROM fcon.record_state WHERE tenant_id = 'default' ORDER BY key"
        ).fetchall()
    return [row[0] for row in rows]


def test_a_read_into_a_dataset_a_flow_reads_is_refused_naming_the_flow(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    a_flow_reads_the_orders(database)

    code, _, err = fcon(capsys, "data", "read", DATASET, a_file(tmp_path, an_order(1)), *BY_SHOP_AND_DAY)

    assert code == 2
    assert err == (
        f"error: the flow shop-flows.orders-sync reads {DATASET}: run the flow instead.\n"
        "  Read a file only into a dataset no flow reads.\n"
    )


def test_18_a_read_into_a_dataset_a_flow_came_to_read_meanwhile_is_refused_at_its_seal(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Fault test 18 (newest-version-wins): a switch records a flow over the dataset while the command reads."""

    def recorded_meanwhile(
        store: Store, context: Context, dataset: Dataset, complete: list[dict[str, object]] | None, seal_fence: Fence
    ) -> object:
        opened = start_read(store, context, dataset, complete, seal_fence=seal_fence)
        a_flow_reads_the_orders(database)  # as a switch would, while the command reads
        return opened

    monkeypatch.setattr("fcon_cli.data.start_read", recorded_meanwhile)

    code, _, err = fcon(capsys, "data", "read", DATASET, a_file(tmp_path, an_order(1)), *BY_SHOP_AND_DAY)

    assert (code, "run the flow instead" in err, kept_versions(database)) == (2, True, [])


def test_18_a_changes_only_read_sealing_part_way_after_a_flow_came_to_read_the_dataset_commits_nothing(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Review 2.1 (newest-version-wins): the check before a seal fences the seals part way too, not only the last."""

    def recorded_meanwhile(
        store: Store, context: Context, dataset: Dataset, complete: list[dict[str, object]] | None, seal_fence: Fence
    ) -> object:
        opened = start_read(
            store, context, dataset, complete, settings=ReadSettings(seal_every=1), seal_fence=seal_fence
        )
        a_flow_reads_the_orders(database)  # as a switch would, before the read's first seal part way
        return opened

    monkeypatch.setattr("fcon_cli.data.start_read", recorded_meanwhile)

    code, _, err = fcon(capsys, "data", "read", DATASET, a_file(tmp_path, an_order(1), an_order(2)), *BY_SHOP_AND_DAY)

    assert (code, "run the flow instead" in err, kept_versions(database), kept_keys(database)) == (2, True, [], [])


def test_18_a_read_sealing_while_a_switch_records_a_flow_over_the_dataset_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    """Fault test 18 (newest-version-wins): the command's last check and its seal are one transaction, under the package's lock."""
    file = a_file(tmp_path, an_order(1))
    ended: list[int] = []
    store = Store(OneConnectionEach(database, "test"), SystemClock(), new_id)
    with store.transaction(RECORDING) as tx:  # a switch recording the flow, under the package's lock, not yet committed
        record_definitions(tx, a_flow_over_the_orders())
        command = threading.Thread(target=lambda: ended.append(main(["data", "read", DATASET, file, *BY_SHOP_AND_DAY])))
        command.start()
        blocker, deadline = backend_pid(tx), time.monotonic() + 20
        while command.is_alive() and not waits_on(database, blocker) and time.monotonic() < deadline:
            time.sleep(0.01)  # the command waits for this switch's lock on the package
        assert waits_on(database, blocker), "the command never waited for the switch's lock"
    command.join(20)

    assert (ended, "run the flow instead" in capsys.readouterr().err, kept_versions(database)) == ([2], True, [])


# The backends that wait for the backend `blocker`, or for one that waits for it, and so on: a row's second
# waiter waits for its first.
BLOCKED_BY = """
    WITH RECURSIVE blocked(pid) AS (
        SELECT pid FROM pg_stat_activity WHERE %(blocker)s = ANY(pg_blocking_pids(pid))
        UNION SELECT waiting.pid FROM pg_stat_activity AS waiting
        JOIN blocked ON blocked.pid = ANY(pg_blocking_pids(waiting.pid))
    )
    SELECT count(*) FROM blocked
"""


def waits_on(database_url: str, blocker: int, waiting: int = 1) -> bool:
    """Whether this many transactions, or more, wait for a lock of the backend `blocker`, directly or behind another waiter."""
    with psycopg.connect(database_url) as connection:
        row = connection.execute(BLOCKED_BY, {"blocker": blocker}).fetchone()
    return row is not None and row[0] >= waiting


@dataclass(frozen=True)
class BackendPid:
    pid: int


def backend_pid(tx: Transaction) -> int:
    """The backend the transaction runs in, which other transactions' lock waits name."""
    found = tx.fetch_one(BackendPid, "SELECT pg_backend_pid() AS pid", {})
    assert found is not None
    return found.pid
