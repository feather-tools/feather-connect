"""What the install tests build, imported by name (pytest's `pythonpath`).

`a_version`: a version of a package in a tenant's registry, its row in the state the test names
and its file's row kept whole, written through the store as a publish leaves them, without its
bytes, which installing and removing never read. `a_library`: a library wheel kept for a version.
`answer_of`: a load check's answer declaring one flow. `requests_of` and `answered`: the version's
install request, and that request answered as a worker answers it. `a_stored_version`: shop-flows
1.3 with its file stored whole, its wheel holding a module of the test's code.
"""

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from registry_kit import a_package_file

from fcon_server.registry.storage import PostgresStorage
from fcon_server.store.context import Context
from fcon_server.store.tables import (
    INSTALL_REQUEST,
    PACKAGE,
    PACKAGE_LIBRARY,
    PUBLISHED_VERSION,
    PUBLISHED_VERSION_LIBRARY,
    STORED_FILE,
)
from fcon_server.store.transaction import Store, Transaction


@dataclass(frozen=True)
class _Id:
    id: UUID


@dataclass(frozen=True)
class Request:
    """An install request as the tests read it."""

    id: UUID
    state: str
    tries: int
    row_version: int


def sha256_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _package_id(tx: Transaction, package: str) -> UUID:
    tx.insert_if_absent(PACKAGE, {"name": package})
    found = tx.fetch_one(
        _Id, "SELECT id FROM fcon.package WHERE tenant_id = %(tenant_id)s AND name = %(name)s", {"name": package}
    )
    assert found is not None
    return found.id


def a_version(
    store: Store, context: Context, version: str = "1.3", *, package: str = "shop-flows", state: str = "published"
) -> UUID:
    """A version of `package` in the tenant's registry, in `state`, its file's row whole; its id."""
    checksum = sha256_of(f"{package} {version}")
    with store.transaction(context) as tx:
        tx.insert_if_absent(STORED_FILE, {"sha256": checksum, "size": 10, "is_complete": True})
        values = {"package_id": _package_id(tx, package), "version": version, "checksum": checksum, "state": state}
        described = {"summary": "The shop's flows.", "contract": 1, "published_at": tx.now()}
        made = tx.insert(PUBLISHED_VERSION, values | ({} if state == "incomplete" else described))
    return UUID(str(made["id"]))


def a_library(
    store: Store, context: Context, version_id: UUID, name: str = "tidy-dates", platform: str = "py3-none-any"
) -> str:
    """A library wheel kept whole, for `platform`, linked to the version; its SHA-256."""
    sha256 = sha256_of(name)
    with store.transaction(context) as tx:
        tx.insert_if_absent(STORED_FILE, {"sha256": sha256, "size": 10, "is_complete": True})
        filename = f"{name.replace('-', '_')}-2.1-{platform}.whl"
        tx.insert_if_absent(PACKAGE_LIBRARY, {"sha256": sha256, "filename": filename, "name": name, "version": "2.1"})
        tx.insert(PUBLISHED_VERSION_LIBRARY, {"version_id": version_id, "library_sha256": sha256})
    return sha256


def answer_of(package: str = "shop-flows", version: str = "1.3", flow: str = "orders-sync") -> bytes:
    """A load check's answer declaring the flow `<package>.<flow>`."""
    declared = {"package": package, "version": version, "flows": [{"name": f"{package}.{flow}"}]}
    return json.dumps(declared).encode()


def requests_of(store: Store, context: Context, version_id: UUID) -> list[Request]:
    """The version's install requests, the latest first."""
    with store.transaction(context) as tx:
        return tx.fetch_all(
            Request,
            "SELECT id, state, tries, row_version FROM fcon.install_request"
            " WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s ORDER BY created_at DESC, id DESC",
            {"version_id": version_id},
        )


def answered(store: Store, context: Context, version_id: UUID, **answer: object) -> UUID:
    """The version's open request answered with `answer` (its `answer` bytes, or `refused_check`, `_problem`, `_fix`)."""
    request = requests_of(store, context, version_id)[0]
    with store.transaction(context) as tx:
        tx.update(INSTALL_REQUEST, {"id": request.id}, {"state": "answered", **answer}, request.row_version)
    return request.id


DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
"""


def a_wheel(files: dict[str, str]) -> bytes:
    """A wheel holding `files`, each name and its text."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def a_stored_version(store: Store, context: Context, folder: Path, code: str = DATASETS) -> UUID:
    """shop-flows 1.3 published with its file stored whole: its module `shop_flows` holding `code`; its id."""
    wheel = a_wheel({"shop_flows/__init__.py": '"""The flows."""\n', "shop_flows/datasets.py": code})
    file = a_package_file(folder, flow_code=wheel)
    PostgresStorage(store, context).write(file.checksum, file.chunks(), file.length)
    with store.transaction(context) as tx:
        values = {"package_id": _package_id(tx, "shop-flows"), "version": "1.3", "checksum": file.checksum}
        described = {"summary": "The shop's flows.", "contract": 1, "published_at": tx.now(), "state": "published"}
        made = tx.insert(PUBLISHED_VERSION, values | described)
    return UUID(str(made["id"]))
