"""A scenario's dataset in the catalog, as test support. The dataset is put
there the way a developer does it: a definitions file for a package of the
scenario's own, recorded with `fcon catalog record <file>`. Nothing is faked
for the stored-data scenarios.
"""

import json
import shutil
import tempfile
import uuid
from pathlib import Path

from support import stack

PACKAGE_PREFIX = "shop-flows-"
DATASET_LOCAL_NAME = "orders"
SOURCE = "shop-api.orders"
# The dataset as the product's own definitions say it: its key, and split by shop and by the day ordered on, in UTC,
# as the reads split it (pages/data_commands.py).
KEY = "order_id"
PARTITION = [{"name": "shop", "kind": "value", "source": "shop"}, {"name": "day", "kind": "day", "source": "ordered_at"}]
TIME_ZONE = "UTC"


def add_dataset(database_url, personal=(), read_by=None):
    """Records a dataset of the scenario's own in the catalog of that
    database, under the default tenant, its fields `personal` marked so, and
    a flow of the local name `read_by` reading it, when given. Returns its
    full name."""
    package = PACKAGE_PREFIX + uuid.uuid4().hex[:6]
    name = "%s.%s" % (package, DATASET_LOCAL_NAME)
    dataset = {"name": name, "source": SOURCE, "key": KEY, "partition": PARTITION, "time_zone": TIME_ZONE,
               "personal": list(personal)}  # fmt: skip
    declared = {"package": package, "version": "1.0", "datasets": [dataset]}
    if read_by is not None:
        declared["flows"] = [{"name": "%s.%s" % (package, read_by), "dataset": name}]
        declared["routes"] = []
    folder = Path(tempfile.mkdtemp(prefix="fcon-definitions-"))
    try:
        path = folder / "definitions.json"
        path.write_text(json.dumps(declared), encoding="utf-8")
        process = stack.start_fcon(["catalog", "record", str(path)], {"FCON_DATABASE_URL": database_url})
        code, out, err, timed_out = stack.finish_fcon(process)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if code != 0 or timed_out:
        raise AssertionError("recording %s failed (exit %s): %s%s" % (name, code, out, err))
    return name
