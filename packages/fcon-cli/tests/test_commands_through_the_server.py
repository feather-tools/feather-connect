"""Convention 22: a command that changes the product's data calls the server with a token (ADR 0064).

The command modules that open the product's database themselves are listed here, each with why it
may: an exception the convention names, a command that only reads, or one still to move. A new
module that opens the store fails the first test until someone lists it on purpose; a listed one
that no longer opens it fails the second, so the list stays true.
"""

import ast
from pathlib import Path

import fcon_cli

EXCEPTION = "an exception of convention 22"
READS = "only reads"
TO_MOVE = "still to move (ADR 0064)"

ALLOWED = {
    "server.py": EXCEPTION,  # fcon server: the product itself
    "worker.py": EXCEPTION,  # fcon worker: the product itself
    "services.py": EXCEPTION,  # opens the store, for the modules listed here
    "db.py": EXCEPTION,  # fcon db upgrade and status: the upgrade step, before the server starts
    "stored_secrets.py": EXCEPTION,  # fcon secrets reseal: needs both keys of the server's machine
    "users.py": EXCEPTION,  # fcon users add and reset-password; disable, enable, set-role, set-grants to move
    "deliveries.py": READS,  # fcon data deliveries, follow, set-aside, waiting
    "connectors.py": READS,  # fcon connectors list and check
    "workers.py": READS,  # fcon workers
    "data.py": TO_MOVE,  # fcon data read; versions and record only read
    "pushing.py": TO_MOVE,  # fcon data push
    "catalog.py": TO_MOVE,  # fcon catalog record
    "connections.py": TO_MOVE,  # fcon connections set, clear, secret, clear-secret
    "operator_settings.py": TO_MOVE,  # fcon settings set, clear
    "readiness.py": TO_MOVE,  # fcon readiness close
    "registry.py": TO_MOVE,  # fcon registry indexes add, remove, limits
    "tokens.py": TO_MOVE,  # fcon tokens add, revoke
}

_CONNECTING = {"open_store", "OneConnectionEach", "upgrade", "migration_status"}  # calls that reach the database


def _is_psycopg_connect(func: ast.expr) -> bool:
    """Whether a call's function is `psycopg.connect`."""
    if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
        return False
    return func.value.id == "psycopg" and func.attr == "connect"


def _opens_the_store(path: Path) -> bool:
    """Whether the module calls what reaches the database: `open_store`, a connection, psycopg's own, a migration."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in _CONNECTING:
            return True
        if _is_psycopg_connect(node.func):
            return True
    return False


def _modules_opening_the_store() -> set[str]:
    """The command modules of fcon_cli that open the store, by their path below the package."""
    root = Path(fcon_cli.__file__).parent
    return {path.relative_to(root).as_posix() for path in root.rglob("*.py") if _opens_the_store(path)}


def test_no_command_module_but_the_listed_ones_opens_the_store():
    assert _modules_opening_the_store() - ALLOWED.keys() == set()


def test_every_listed_module_still_opens_the_store():
    assert ALLOWED.keys() - _modules_opening_the_store() == set()
