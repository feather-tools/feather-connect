"""The developer's terminal for stored data: `fcon data read`, `fcon data
versions` and `fcon data record` typed at a prompt, with a JSON-lines file of
orders written for the scenario, and what they printed (design decision 12 of
the stored-versions change). The commands, their flags, the file's shape and
every output line the steps rely on live here; the steps only ask questions.

Each command runs against the database of the product the scenario talks to
(the run's), with only that address as its setting. The scenario's dataset is
put into that database's catalog directly (support/catalog.py): the one thing
the product cannot yet be made to do from outside.

The product refuses `fcon data read` for a dataset a flow reads ("run the flow
instead", newest-version-wins design decision 6). So only the datasets the
stored-data scenarios give themselves (`give_dataset`) are read with the
command; a project's dataset, which its flows read, is read in as setup through
support/setup_read.py, which calls the same functions without the command's
check and prints what the command prints (the owner, 26-Dec-2026: a test way
in, never a flag of the product).
"""

import json
import os
import re
import tempfile
from datetime import datetime

import psycopg

from pages.database_commands import TRACEBACK, Result
from support import catalog, stack

SETUP_READ = stack.ACCEPTANCE / "support" / "setup_read.py"
LEAVE_KILLED_FLAG = "--leave-killed"

DATA = "data"
READ = "read"
VERSIONS = "versions"
RECORD = "record"
KEY_FLAG = "--key"
BY_FLAG = "--by"
TIME_ZONE_FLAG = "--time-zone"
COMPLETE_FLAG = "--complete"
SLICE_FLAG = "--slice"
ALLOW_EMPTY_FLAG = "--allow-empty"
RECORDS_FLAG = "--records"
AS_OF_FLAG = "--as-of"
DATABASE_SETTING = "FCON_DATABASE_URL"
# The suite reads a command's output as UTF-8 (slice names hold a "·"), so the
# pipe is UTF-8 on every system, Windows included.
PIPE_ENCODING = {"PYTHONIOENCODING": "utf-8"}

# The scenarios' dataset: orders, keyed by their number, split by shop and by
# the day they were ordered on, in UTC.
KEY = "order_id"
SCHEME = "shop,day:ordered_at"
TIME_ZONE = "UTC"
LINE_KEY = "line_id"  # an order line's key (the deliveries scenarios)
DEFAULT_AMOUNT = "10.00"
CHANGED_AMOUNT = "11.00"  # an amount that differs from the default
ORDER_TIME = "09:%02d:00Z"  # an order's time of day; the minute keeps orders apart

# -- the output lines of decision 12 ----------------------------------------

_COUNTS = r"(\d+) read, (\d+) added, (\d+) changed, (\d+) deleted, (\d+) unchanged"
SEALED = re.compile(r'^sealed version (\d+) of "(.+)" \(commit (\d+), ([^)]+)\): ' + _COUNTS + "$")
NOTHING_CHANGED = re.compile(r'^nothing changed in "(.+)": (\d+) read, (\d+) unchanged; no version stored$')
VERSION_LINE = re.compile(r"^  version (\d+)\s+commit (\d+)\s+(.+?)\s+" + _COUNTS + "$")
NO_VERSIONS = "  no versions"
RECORD_LINE = re.compile(r"^    (\S+) (added|changed|deleted)$")
# Under a version, before its records: the state of each dataset its read's transforms looked up
# (route-transforms decision 4), "    looked up shop-orders.customers as of version 1 (commit 3)".
LOOKED_UP_LINE = re.compile(r"^    looked up (\S+) as of version (\d+) \(commit (\d+)\)$")
COMPLETE = "complete"
RECORD_HEADER = re.compile(r"^record (\S+)$")
SLICE_LINE = re.compile(r"^slice: (.+)$")
LAST_CHANGED = re.compile(r"^last changed by: version (\d+) \(commit (\d+)\)$")
AT_SOURCE = re.compile(r"^at the source: (present|removed)$")
FIELD_LINE = re.compile(r"^  ([^:\s]+): (.*)$")
REMOVED = "removed"
ERROR_PREFIX = "error:"
WOULD_EMPTY = "empt"  # the refusal says the slice would be emptied (empty, emptied)
# The refusal of a read into a dataset a flow reads names the flow and says to run it instead (newest-version-wins,
# design decision 6: "a flow reads orders: run the flow instead").
RUN_THE_FLOW = "run the flow instead"
KILLED_READ = re.compile(r"read (\S+) left open")  # what support/setup_read.py says of a read it left killed
# The states of a read's versions: a killed read's are cleaned up once another read takes its slice over.
_READ_STATES = "SELECT state FROM fcon.version WHERE read_id = %(read_id)s"


def day_of(text):
    """A date from a scenario's words, such as '18 Oct 2026'."""
    return datetime.strptime(text, "%d %b %Y").date()


def slice_name(shop, day):
    """The business name of one shop's orders of one day: 'Shop 12 · 18 Oct 2026'."""
    return "Shop %d · %d %s" % (shop, day.day, day.strftime("%b %Y"))


def slice_values(shop, day):
    """The same slice as `--slice` names it: 'shop=12,day=2026-10-18'."""
    return "shop=%d,day=%s" % (shop, day.isoformat())


class Order:
    """One order as the scenario's source returns it."""

    def __init__(self, order_id, shop, day, amount=DEFAULT_AMOUNT):
        self.order_id = order_id
        self.shop = shop
        self.day = day
        self.amount = amount
        self.customer = None  # who ordered it, when the scenario says

    def copy(self, **changes):
        order = Order(self.order_id, self.shop, self.day, self.amount)
        order.customer = self.customer
        for name, value in changes.items():
            setattr(order, name, value)
        return order

    def json_line(self):
        """The order as one JSON object, its amount a number with two decimals
        (written by hand: json.dumps would print 10.00 as 10.0)."""
        ordered_at = "%sT%s" % (self.day.isoformat(), ORDER_TIME % (self.order_id % 60))
        customer = "" if self.customer is None else ', "customer": %s' % json.dumps(self.customer)
        return '{"order_id": %d, "shop": %d, "ordered_at": "%s", "amount": %s%s}' % (
            self.order_id, self.shop, ordered_at, self.amount, customer,
        )  # fmt: skip


class Version:
    """One sealed version of a slice, as `fcon data versions` lists it."""

    def __init__(self, number, commit, kind, counts):
        self.number = number
        self.commit = commit
        self.kind = kind
        self.counts = counts  # (read, added, changed, deleted, unchanged)
        self.records = []  # (key, how), with --records
        self.lookups = []  # (dataset, version, commit) its read's transforms looked up

    def record_keys(self):
        return [key for key, _ in self.records]

    def __repr__(self):
        return "version %d (commit %d, %s): %r %r" % (self.number, self.commit, self.kind, self.counts, self.records)


class FollowedRecord:
    """One record as `fcon data record` shows it."""

    def __init__(self, key):
        self.key = key
        self.slice = None
        self.last_changed_by = None  # (version, commit), now only
        self.at_source = None  # 'present' or 'removed'
        self.fields = {}  # name -> the text shown


class DataCommands:
    def __init__(self, world):
        self.world = world
        self.dataset = None  # the scenario's dataset, by full name
        self.allows_empty = False
        self.orders = {}  # order_id -> the order as last read
        self.read_slice = None  # (shop, day) of the scenario's reads
        self.named_slice = None  # the slice a step named last
        self.result = None
        self.followed = None  # the record followed last
        self.results = []
        self.by_command = set()  # the datasets read with `fcon data read` itself: those no project's flow reads
        self.killed_read = None  # the id of a read left as a killed command leaves it
        self.killed_file = []  # the orders of that read's file

    # -- the dataset -----------------------------------------------------

    def give_dataset(self, allows_empty=False, personal=(), read_by=None):
        """As setup: a dataset of orders of the scenario's own, in the catalog of a database of its own, which
        the scenario's dashboard is started on (pages/connection_pages.py); its fields `personal` marked so; read
        by a flow of that local name when `read_by` names one. `fcon data read` itself reads into it."""
        if self.world.scenario_database is None:
            self.world.own_database(upgraded=True)
        self.dataset = catalog.add_dataset(self.world.scenario_database, personal, read_by)
        self.by_command.add(self.dataset)
        self.allows_empty = allows_empty
        self.world.screen.note("a dataset %s in the catalog (as setup)%s" % (
            self.dataset, ", read by the flow %s" % read_by if read_by else ""))  # fmt: skip

    def use_dataset(self, name):
        """The scenario's dataset is one its project declares, recorded in the catalog (the deliveries scenarios)."""
        self.dataset = name

    def dataset_name(self):
        """The scenario's dataset, by full name."""
        return self._dataset()

    def _dataset(self):
        if self.dataset is None:
            raise AssertionError("the scenario has no dataset yet")
        return self.dataset

    # -- running a command -----------------------------------------------

    def _run(self, arguments):
        settings = {DATABASE_SETTING: self.world.product_database_url(), **PIPE_ENCODING}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon([DATA, *arguments], settings))
        result = Result(" ".join([DATA, *arguments]), code, out, err, timed_out)
        self.world.screen.command("fcon " + result.command, out + err, code)
        self.results.append(result)
        self.result = result
        return result

    def _read(self, dataset, path, flags):
        """`fcon data read <dataset> <path> <flags>`: the command itself for a dataset of the scenario's own; for a
        project's, which a flow reads, the same read done as setup through support/setup_read.py."""
        if dataset in self.by_command:
            return self._run([READ, dataset, path, *flags])
        return self._setup_read([dataset, path, *flags])

    def _setup_read(self, arguments):
        """support/setup_read.py with those arguments: its answer, read as the command's."""
        settings = {DATABASE_SETTING: self.world.product_database_url(), **PIPE_ENCODING}
        code, out, err, timed_out = stack.finish_fcon(stack.start_workspace_python(SETUP_READ, arguments, settings))
        result = Result(" ".join([DATA, READ, *arguments]), code, out, err, timed_out)
        self.world.screen.command("fcon %s (as setup, past the check of a dataset a flow reads)" % result.command,
                                  out + err, code)  # fmt: skip
        self.results.append(result)
        self.result = result
        return result

    def _read_file(self, orders, extra=()):
        """`fcon data read` of a JSON-lines file holding `orders`, in order."""
        handle, path = tempfile.mkstemp(prefix="fcon-orders-", suffix=".jsonl")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.writelines(order.json_line() + "\n" for order in orders)
            arguments = [KEY_FLAG, KEY, BY_FLAG, SCHEME, TIME_ZONE_FLAG, TIME_ZONE]
            result = self._read(self._dataset(), path, [*arguments, *extra])
        finally:
            os.remove(path)
        if result.ended_well():
            for order in orders:
                self.orders[order.order_id] = order
        return result

    @staticmethod
    def _as_setup(result):
        if not result.ended_well():
            raise AssertionError("the read did not end well; %r" % result)
        return result

    # -- reads -------------------------------------------------------------

    def read_orders(self, ids, shop, day, amount=DEFAULT_AMOUNT, setup=False):
        """A changes-only read of those orders of one shop and day."""
        self.read_slice = (shop, day)
        result = self._read_file([Order(order_id, shop, day, amount) for order_id in ids])
        return self._as_setup(result) if setup else result

    def read_order_for(self, order_id, customer):
        """As setup: a read of that one order of shop 12, ordered by `customer` on 18 Oct 2026."""
        self.read_slice = (12, day_of("18 Oct 2026"))
        order = Order(order_id, *self.read_slice)
        order.customer = customer
        return self._as_setup(self._read_file([order]))

    def _known(self, order_id):
        if order_id not in self.orders:
            raise AssertionError("the scenario has not read order %d yet" % order_id)
        return self.orders[order_id]

    def read_again(self, changed=None, amount=CHANGED_AMOUNT, setup=False):
        """Every order read so far, again; the one `changed` with another amount."""
        orders = [
            order.copy(amount=amount) if order.order_id == changed else order
            for order in sorted(self.orders.values(), key=lambda order: order.order_id)
        ]  # fmt: skip
        result = self._read_file(orders)
        return self._as_setup(result) if setup else result

    def read_one_again(self, order_id, amount=None, day=None, setup=False):
        """One order read so far, alone, with a new amount or day."""
        order = self._known(order_id)
        changes = {name: value for name, value in (("amount", amount), ("day", day)) if value is not None}
        result = self._read_file([order.copy(**changes)])
        return self._as_setup(result) if setup else result

    def read_again_of_day(self, day_of_month, month, changed, amount=CHANGED_AMOUNT, setup=False):
        """Every order read so far of that day ('18', 'Oct'), again; the one `changed` with another amount."""
        orders = [
            order.copy(amount=amount) if order.order_id == changed else order
            for order in sorted(self.orders.values(), key=lambda order: order.order_id)
            if order.day.day == day_of_month and order.day.strftime("%b") == month
        ]  # fmt: skip
        if not orders:
            raise AssertionError("the scenario has read no orders of %d %s" % (day_of_month, month))
        self.read_slice = (orders[0].shop, orders[0].day)
        result = self._read_file(orders)
        return self._as_setup(result) if setup else result

    def read_order_line(self, dataset, line_id, order_id, setup=False):
        """`fcon data read` of one order line, naming its order, into the order lines' dataset (not split)."""
        handle, path = tempfile.mkstemp(prefix="fcon-order-lines-", suffix=".jsonl")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.write('{"%s": %d, "order_id": %d, "quantity": 1}\n' % (LINE_KEY, line_id, order_id))
            result = self._read(dataset, path, [KEY_FLAG, LINE_KEY])
        finally:
            os.remove(path)
        return self._as_setup(result) if setup else result

    def read_unsplit(self, dataset, key, records, setup=False):
        """`fcon data read` of those records, given as dicts, into a dataset kept in one slice."""
        return self._read_records(dataset, [KEY_FLAG, key], records, setup)

    def read_split(self, dataset, key, records, setup=False):
        """`fcon data read` of those records, given as dicts, into a dataset split by shop and by day."""
        return self._read_records(dataset, [KEY_FLAG, key, BY_FLAG, SCHEME, TIME_ZONE_FLAG, TIME_ZONE], records, setup)

    def read_whole_slice(self, dataset, key, field, value, lines):
        """`fcon data read --complete` of one slice of a dataset split by the value of `field`: `lines`, one
        JSON object each, are all its records, so one it had and is not among them is deleted; none empties it."""
        flags = [KEY_FLAG, key, BY_FLAG, field, COMPLETE_FLAG, SLICE_FLAG, "%s=%s" % (field, value)]
        return self._read_lines(dataset, flags if lines else [*flags, ALLOW_EMPTY_FLAG], lines)

    def _read_records(self, dataset, flags, records, setup):
        result = self._read_lines(dataset, flags, [json.dumps(record) for record in records])
        return self._as_setup(result) if setup else result

    def _read_lines(self, dataset, flags, lines):
        """`fcon data read <dataset> <file> <flags>`, the file holding `lines`."""
        handle, path = tempfile.mkstemp(prefix="fcon-records-", suffix=".jsonl")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.writelines(line + "\n" for line in lines)
            return self._read(dataset, path, flags)
        finally:
            os.remove(path)

    def leave_killed_read(self, ids, shop, day, stored):
        """As setup: a read of a file of those orders into the scenario's dataset, killed once it had stored the
        first `stored` of them: left as a killed command leaves it, never sealed, its lease run out more than five
        minutes ago (support/setup_read.py). The file is kept for the read again."""
        self.read_slice = (shop, day)
        self.killed_file = [Order(order_id, shop, day) for order_id in ids]
        handle, path = tempfile.mkstemp(prefix="fcon-killed-", suffix=".jsonl")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.writelines(order.json_line() + "\n" for order in self.killed_file[:stored])
            flags = [KEY_FLAG, KEY, BY_FLAG, SCHEME, TIME_ZONE_FLAG, TIME_ZONE, LEAVE_KILLED_FLAG]
            result = self._setup_read([self._dataset(), path, *flags])
        finally:
            os.remove(path)
        self._as_setup(result)
        found = KILLED_READ.search(result.output)
        if found is None:
            raise AssertionError("the killed read was not left open; %r" % result)
        self.killed_read = found.group(1)

    def read_file_again(self):
        """The developer reads the killed read's file into the dataset again, with the command."""
        return self._read_file(self.killed_file)

    def read_succeeded(self):
        """Why the last read did not end well, sealing a version, if it did not."""
        result = self.result
        if result is not None and result.ended_well() and self.sealed_numbers(result):
            return None
        return "expected the read to end well, sealing a version; %r" % result

    def nothing_kept_of_killed(self):
        """Why the killed read left a version open or sealed, or the slice has other than the one version of the
        read again, holding the whole file, if it does."""
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            states = [row[0] for row in connection.execute(_READ_STATES, {"read_id": self.killed_read}).fetchall()]
        found, result = self.versions()
        held = sorted(key for version in found for key in version.record_keys())
        wanted = sorted(str(order.order_id) for order in self.killed_file)
        if set(states) & {"open", "sealed"} or len(found) != 1 or held != wanted:
            return "the killed read's versions are %r; the slice's versions %r; %r" % (states, found, result)
        return None

    def refused_for_flow(self, flow):
        """Why the last read was not refused, naming the flow that reads the dataset and saying to run it, if not."""
        result = self.result
        text = result.output + result.errors if result is not None else ""
        if (result is not None and not result.timed_out and result.exit_code != 0 and TRACEBACK not in text
                and flow in text and RUN_THE_FLOW in text.lower()):  # fmt: skip
            return None
        return "expected a refusal naming the flow %r and saying %r; %r" % (flow, RUN_THE_FLOW, result)

    def nothing_kept(self):
        """Why the dataset holds a version of the slice of the last read, if it does."""
        found, result = self.versions()
        return None if not found else "the slice has versions %r; %r" % (found, result)

    @staticmethod
    def sealed_numbers(result):
        """The numbers of the versions a read said it sealed."""
        return [int(found.group(1)) for found in map(SEALED.match, result.output.splitlines()) if found]

    def read_twice_in_one_read(self, order_id, shop, day, first, second):
        """One read holding the same order twice, with two amounts."""
        self.read_slice = (shop, day)
        return self._read_file([Order(order_id, shop, day, first), Order(order_id, shop, day, second)])

    def read_slice_in_full(self, ids):
        """A complete read of the scenario's slice, returning only those orders."""
        if self.read_slice is None:
            raise AssertionError("the scenario has read no slice yet")
        extra = [COMPLETE_FLAG, SLICE_FLAG, slice_values(*self.read_slice)]
        if self.allows_empty:
            extra.append(ALLOW_EMPTY_FLAG)
        return self._read_file([self._known(order_id) for order_id in ids], extra)

    # -- versions ----------------------------------------------------------

    def name_slice(self, name):
        """The slice later steps mean by 'its' and 'version N'."""
        self.named_slice = name

    def current_slice(self):
        """The business name of the slice the scenario means now: named last, else read last."""
        return self._slice()

    def _slice(self):
        if self.named_slice is not None:
            return self.named_slice
        if self.read_slice is not None:
            return slice_name(*self.read_slice)
        raise AssertionError("no slice has been named or read yet")

    def versions(self, name=None):
        """The sealed versions of a slice (the one meant now, when no name), with their records."""
        name = name or self._slice()
        result = self._run([VERSIONS, self._dataset(), RECORDS_FLAG])
        if not result.ended_well():
            raise AssertionError("`fcon data versions` did not end well; %r" % result)
        slices = {}
        current = None
        for line in result.output.splitlines():
            if not line.strip():
                continue
            version = VERSION_LINE.match(line)
            record = RECORD_LINE.match(line)
            looked_up = LOOKED_UP_LINE.match(line)
            if looked_up and current is not None and slices[current]:
                dataset, number, commit = looked_up.groups()
                slices[current][-1].lookups.append((dataset, int(number), int(commit)))
            elif version and current is not None:
                number, commit, kind, *counts = version.groups()
                slices[current].append(Version(int(number), int(commit), kind, tuple(int(n) for n in counts)))
            elif record and current is not None and slices[current]:
                slices[current][-1].records.append(record.groups())
            elif line == NO_VERSIONS and current is not None:
                continue
            elif not line.startswith(" "):
                current = line.strip()
                slices.setdefault(current, [])
            else:
                raise AssertionError("cannot read the line %r of `fcon data versions`; %r" % (line, result))
        return slices.get(name, []), result

    def version(self, number):
        """(version, why): that version of the slice meant now."""
        found, result = self.versions()
        by_number = {version.number: version for version in found}
        if number not in by_number:
            raise AssertionError("%r has no version %d; %r" % (self._slice(), number, result))
        return by_number[number], result

    # -- following a record ------------------------------------------------

    def follow(self, order_id, as_of=None):
        """`fcon data record` of that order (as of a commit, when given), read."""
        arguments = [RECORD, self._dataset(), str(order_id)]
        if as_of is not None:
            arguments += [AS_OF_FLAG, str(as_of)]
        result = self._run(arguments)
        if not result.ended_well():
            raise AssertionError("`fcon data record` did not end well; %r" % result)
        followed = None
        for line in result.output.splitlines():
            header = RECORD_HEADER.match(line)
            if header:
                followed = FollowedRecord(header.group(1))
                continue
            if followed is None or not line.strip():
                continue
            if found := SLICE_LINE.match(line):
                followed.slice = found.group(1)
            elif found := LAST_CHANGED.match(line):
                followed.last_changed_by = (int(found.group(1)), int(found.group(2)))
            elif found := AT_SOURCE.match(line):
                followed.at_source = found.group(1)
            elif found := FIELD_LINE.match(line):
                followed.fields[found.group(1)] = found.group(2)
        if followed is None or followed.key != str(order_id):
            raise AssertionError("`fcon data record` showed no record %d; %r" % (order_id, result))
        self.followed = (followed, result)
        return self.followed

    def _followed(self):
        if self.followed is None:
            raise AssertionError("no record has been followed yet")
        return self.followed

    def shows_amount(self, amount):
        """(yes?, why): the record followed last shows that amount."""
        followed, result = self._followed()
        return followed.fields.get("amount") == amount, "amount %r; %r" % (followed.fields.get("amount"), result)

    def shows_slice(self, name):
        followed, result = self._followed()
        return followed.slice == name, "slice %r; %r" % (followed.slice, result)

    def removed_at_source(self):
        followed, result = self._followed()
        return followed.at_source == REMOVED, "at the source: %r; %r" % (followed.at_source, result)

    def last_changed_by(self, number):
        followed, result = self._followed()
        changed = followed.last_changed_by
        return changed is not None and changed[0] == number, "last changed by %r; %r" % (changed, result)

    # -- what a read said --------------------------------------------------

    def told_nothing_changed(self):
        """(yes?, why): the last read ended well, saying nothing changed in the scenario's slice."""
        result = self.result
        if result is None:
            return False, "no `fcon data` command has been run yet"
        name = slice_name(*self.read_slice)
        said = [found.group(1) for found in map(NOTHING_CHANGED.match, result.output.splitlines()) if found]
        sealed = [line for line in result.output.splitlines() if SEALED.match(line)]
        ok = result.ended_well() and name in said and not sealed
        return ok, "expected: nothing changed in %r, no version sealed; %r" % (name, result)

    def refused_would_empty(self):
        """(yes?, why): the last read was refused, an error line saying the
        scenario's slice would be emptied, with no stack trace."""
        result = self.result
        if result is None:
            return False, "no `fcon data` command has been run yet"
        name = slice_name(*self.read_slice)
        text = result.output + result.errors
        errors = [line for line in result.lines() if line.startswith(ERROR_PREFIX)]
        ok = (
            not result.timed_out
            and result.exit_code != 0
            and TRACEBACK not in text
            and name in text
            and any(WOULD_EMPTY in line for line in errors)
        )
        return ok, "expected a refusal naming %r as emptied; %r" % (name, result)
