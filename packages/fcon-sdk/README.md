# fcon-sdk

The flow library of Feather Connect: `import fcon_sdk as fc`. It imports neither the server nor the
command line (ADR 0002). The contract it implements is issue #49's design; its version is
`fc.CONTRACT`.

```python
from typing import Literal

import fcon_sdk as fc


class CrmSettings(fc.Settings):
    batch_size: int = 500
    region: Literal["eu", "in"] = "in"
    token: fc.Secret = fc.Secret("crm_token")  # a name; its value comes from the environment


class Crm(fc.Destination):
    write_mode = "upsert"  # how its routes write: "upsert", "replace_slice" or "append"
    repeat_safe = "idempotency_key"  # how sending a change twice does no harm
    settings = CrmSettings

    def write_each(self, ctx, change):  # or write(ctx, block) for bulk writes
        return fc.Outcome("applied")


orders = fc.Dataset(
    "orders",
    source=ShopDatabase("shop.orders"),
    key="order_id",
    partition=fc.ByDay("created_at"),
    change=fc.Cursor("updated_at"),
    shape={"order_id": int, "total": Decimal},
)
flow = fc.Flow("orders-sync", orders, to=[Warehouse("dw"), Crm("crm")], schedule="*/15 * * * *")
```

- **Declarations** (`Dataset`, `Flow`, `Route`) are plain data, checked when they are made: a
  mistake raises `fc.FlowCodeError` with `code`, `where`, `message` and `fix`. A dataset's
  `fingerprint_exclude=("read_at",)` names fields that change on every read, so a record read again
  with only those different is unchanged; `partition_labels=fn` gives each slice the labels the hub
  shows it by, `fn(values)` returning a text of at most 200 characters for a field of the split.
- **Connectors** subclass `fc.Source` (`read`, optionally `fetch`, `list_all`) or
  `fc.Destination` (`write` or `write_each`, `find` when it searches first). What `fetch` must do
  is below, in "A source's `fetch`".
- **Settings** resolve from the environment (on a hub, the operator's values), else the code:
  `CrmSettings.resolve(environment=..., secrets=...)` gives the values and the layer that set each. A secret declared `token: fc.Secret | None = fc.Secret("crm_token")` may be left
  unset: it is then `None`.
- **The catalog:** `fc.write_catalog(path, fc.import_declarations("shop_flows"), package="shop-flows",
  version="1.0")` writes the file `fcon catalog record` takes.
- **The shared core**, `fcon_sdk.core`: fingerprints, the shape check, a record's partition, keys
  and idempotency keys, order, split pieces, `maybe_sent` and the order of `find()` calls. The
  server and the in-memory engine both run it (ADR 0025). It is internal, as is the package host,
  `fcon_sdk.boundary`: any release may change them.
- **For connector authors** (ADR 0067), promised stable between versions: `fcon_sdk.kit` (a
  connector package's declarations), `kit.web` (what `ctx.http` answers: `WebAnswer`,
  `PassingAnswer`, `RedirectedElsewhere`), `kit.exact_json` (`exact_json`, `read_exact_json`),
  `kit.signing_in` (`SignInFail`) and `kit.frames` (`DELETED_KEYS_CAP`). A connector or template
  package of this workspace imports nothing else of the flow library's insides, checked by
  `tests/test_import_rule.py`.

## A source's `fetch`

`fetch(ctx, keys)` gives the records of those keys as the source has them now, in blocks, and a
`Deleted` for each key it has no record of. The hub uses it to settle what a list or an event can't:

- **Events** that name a record: the hub asks for the record by its key, so it always has the
  current one.
- **Two reads that disagree.** A comparison listed order 1001 as "paid"; meanwhile the order's
  event fetched it as "shipped". The hub can't tell which is newer, so it asks once more, and that
  answer wins.
- **Deletes.** A full read, or a comparison, deletes a record only when `fetch` says it is gone.
  A record the list left out is asked for: found, it stays; `Deleted`, it is deleted; an error, it
  is kept.

So `fetch` must read current data: the source's own system, never a cache, a nightly export or a
replica that lags. A lagging copy can answer a new question with an old record, and no order of
questions shows it: the older version would win. Raise an error for a key it could not read; never
give a `Deleted` for it, as that deletes the record.

**A source without `fetch`** can't delete through a full read: a record its list no longer has is
kept, counted in the read's log, and `fcon check` warns (`full-read-without-fetch`). Nor can its
pushed data be compared on a schedule: `fcon check` refuses that flow (`comparison-without-fetch`).
Its events may still say a record was deleted: that is the source's own word, and is trusted.
Once a pushed dataset's source has `fetch`, a later version can't take it away: the switch is
refused. Keep `fetch`, or put that data in a new dataset.

`check_fetch`, in the connector kit below, checks a source's `fetch`. In a flow's tests,
`FetchingMemorySource` is a `MemorySource` that also fetches, so a full read deletes a record taken
out with `remove`.

## Starting a project

The `fcon` command's project commands (`docs/project-commands.md`) make, check, test and
build a project without a server. `fcon dev` runs a flow, on a hub on your own machine:

```sh
fcon new flow orders-sync      # in an empty folder: the project, the flow and its test
fcon new connector crm         # a connector, its settings and the connector kit's checks
fcon check                     # every finding, offline; --json for a program
fcon test                      # the project's tests
fcon build                     # the wheel and the catalog file, in dist/
fcon dev orders-sync           # tries the flow on a hub of your own
```

A hub uses a connector's defaults from the code and the values its operator sets; secrets are set
only there. `fcon check` warns of a setting with no default, which each environment has to give.

## Testing a flow

The in-memory engine (`fcon_sdk.engine.MemoryEngine`) runs a flow once, in one process, with no
server or database: it reads in blocks, runs the dataset transforms and the shape check, finds
what changed, seals a version per slice and delivers it to each route, with the shared core's
rules. It keeps what it read between runs, so a second run sends only what changed. The test kit
is `fcon_sdk.testing`; install `fcon-sdk[testing]` and turn its fixtures on in the project's
`conftest.py` (ADR 0026):

```python
pytest_plugins = ["fcon_sdk.testing.plugin"]  # fcon_engine and fcon_clock
```

```python
from fcon_sdk.testing import Faults, MemoryDestination, MemorySource

from shop_flows.flows import flow


def test_orders_sync(fcon_engine, fcon_clock):
    source = MemorySource([{"order_id": 1001, "updated_at": 1}], key="order_id", cursor="updated_at")
    dw = MemoryDestination("dw", Faults(retries=2))  # asks twice to try again
    result = fcon_engine.run(flow, sources={"orders": source}, destinations={"dw": dw})
    assert [change.key for change in result.received("dw")] == ["1001"]
    assert len(result.ledger("dw")) == 3  # three attempts, one idempotency key
```

What a route's approval holds waits in a flow's test as it does on the server, by the rules the
flow's code gives; an operator's settings are not there. A test says what waits and why in one
line, then approves or rejects it, and the next run sends what was approved:

```python
def test_clearance_items_wait(fcon_engine):
    source = MemorySource([{"item": 1001}, {"item": 1002, "clearance": True}], key="item")
    given = {"sources": {"prices": source}, "destinations": {"tills": MemoryDestination("tills")}}
    result = fcon_engine.run(flow, **given)
    assert [(each.key, each.rule) for each in result.holds("tills")] == [("1002", "clearance-items")]
    fcon_engine.approve(flow, "tills", "1002")  # or reject(flow, "tills", "1002", reason="mistyped")
    assert [change.key for change in fcon_engine.run(flow, **given).received("tills")] == ["1002"]
```

- **What waits** (`result.holds(route)`): each change's `key`, `op`, `reason` in words and `rule`,
  the `record` that would be sent beside the `current` one, and how many later changes wait
  `behind` it. A delivery that waits whole is `held` in `result.deliveries(route)`.
- **Deciding**: `approve` and `reject` take the records' keys, or none for all that waits. What
  was rejected is in the next run's `result.set_aside(route)`, with the reason.
- **A mass delete waits unless the flow says otherwise**: a test in which a route has 20 records
  and 10 are deleted sees the 10 wait. Fewer than 10 never do. A `Full()` read deletes only what
  its source, asked by key, says is gone, so such a test uses `FetchingMemorySource`.
- **The result** (`RunResult`): `counts`, `read_failure`, and per route `received`, `set_aside`,
  `holds`, `ledger` and `deliveries`.
- **Memory connectors:** `MemorySource` (`put`, `remove`, `delete`), `FetchingMemorySource` (the
  same, with `fetch`), `MemoryDestination` (by key), `RecordingDestination` (every block it was sent), `SearchFirstDestination` (`find()`).
- **Faults** (`Faults`): refuse a record, ask to try again (after a wait), crash mid-write, fail
  for good, leave a change without an outcome. Waits pass on the engine's clock, never for real.
- **The connector kit**, for a connector's own tests: `check_resend_after_crash`,
  `check_resend_after_retry` (no record twice at the destination) and `check_source_resumes` (no
  record lost when the read resumes from any position it gave). Records given to the resend checks
  that share a key are sent as that key's pieces, as a route transform's split sends them
  (`1001#0`, `1001#1`): a destination's `find()` must search by `change_id`, never by the key,
  or the check fails. `check_current` is for a destination with `current`, which says what it has
  now: asking changes nothing, a record not there or deleted is None, and one written is given
  back with each field under the name it was sent with. `check_fetch` is for a source with `fetch`:
  each record comes as its read gives it, and a key it has no record of is `Deleted`.
- **The contract scenarios** (`fcon_sdk.testing.contract.CONTRACT_SCENARIOS`): what every engine
  must do; the in-memory engine passes them, and the Postgres engine will (issue 54).
