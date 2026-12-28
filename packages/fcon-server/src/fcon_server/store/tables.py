"""The product's tables, each described once (design § The store).

Each gives its name in full, its key (starting with `tenant_id`), whether its rows change (then
it has `updated_at`, `updated_by` and `row_version`), and its secret columns, which the audit log
never shows. A test checks each against the database.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Table:
    """One table as the store writes it: its full name, its key, whether its rows change, its secrets."""

    name: str
    key: tuple[str, ...]
    changes: bool
    secret: frozenset[str] = frozenset()


TENANT = Table("fcon.tenant", key=("tenant_id",), changes=True)

USER = Table("fcon.user", key=("tenant_id", "id"), changes=True, secret=frozenset({"password_hash"}))
SESSION = Table("fcon.session", key=("tenant_id", "id"), changes=True, secret=frozenset({"id_hash", "form_token"}))
SIGN_IN_ATTEMPT = Table("fcon.sign_in_attempt", key=("tenant_id", "id"), changes=False)

# The stored data (stored-versions, design § Tables). Record state, record blocks and snapshot
# blocks are written in bulk, set-based and not audited per row (ADR 0022).
PARTITION = Table("fcon.partition", key=("tenant_id", "id"), changes=True)
VERSION = Table("fcon.version", key=("tenant_id", "id"), changes=True)
RECORD_BLOCK = Table("fcon.record_block", key=("tenant_id", "id", "created_at"), changes=False)
RECORD_STATE = Table("fcon.record_state", key=("tenant_id", "id"), changes=True)
DATASET_PROGRESS = Table("fcon.dataset_progress", key=("tenant_id", "dataset_id"), changes=True)
SNAPSHOT_BASE = Table("fcon.snapshot_base", key=("tenant_id", "id"), changes=True)
SNAPSHOT_BLOCK = Table("fcon.snapshot_block", key=("tenant_id", "id"), changes=False)
SNAPSHOT_PIN = Table("fcon.snapshot_pin", key=("tenant_id", "id"), changes=False)
STORED_DATA = (
    PARTITION,
    VERSION,
    RECORD_BLOCK,
    RECORD_STATE,
    DATASET_PROGRESS,
    SNAPSHOT_BASE,
    SNAPSHOT_BLOCK,
    SNAPSHOT_PIN,
)

PACKAGE_VERSION = Table("fcon.package_version", key=("tenant_id", "id"), changes=False)
CATALOG_ENTRY = Table("fcon.catalog_entry", key=("tenant_id", "id"), changes=True)
CATALOG_DEFINITION = Table("fcon.catalog_definition", key=("tenant_id", "id"), changes=False)
OPERATOR_SETTING = Table("fcon.operator_setting", key=("tenant_id", "id"), changes=True)
# A connector package a package version's code binds, with what it offers (connector-packages, design decision 6).
CONNECTOR_PACKAGE_USE = Table("fcon.connector_package_use", key=("tenant_id", "id"), changes=False)

# The engine's (ADR 0028): only fcon_server.engine writes them. A claim token is never shown.
RUN = Table("fcon.run", key=("tenant_id", "id"), changes=True)
TASK = Table("fcon.task", key=("tenant_id", "id"), changes=True, secret=frozenset({"claim_token"}))
TASK_ATTEMPT = Table("fcon.task_attempt", key=("tenant_id", "id"), changes=False, secret=frozenset({"claim_token"}))
ENGINE = (RUN, TASK, TASK_ATTEMPT)

# A task's log lines (basic-dashboard, design decision 1): written set-based by the worker, not
# audited per row (ADR 0037).
TASK_LOG_LINE = Table("fcon.task_log_line", key=("tenant_id", "id"), changes=False)

# A worker's heartbeat (engine-workers, design decision 6): only fcon_server.worker writes it.
WORKER = Table("fcon.worker", key=("tenant_id", "id"), changes=True)

# An API token (server-commands, design decision 1): only its SHA-256 is kept, never shown.
API_TOKEN = Table("fcon.api_token", key=("tenant_id", "id"), changes=True, secret=frozenset({"token_hash"}))

# The delivery ledger (delivery-ledger, design § Tables). Answers are written in bulk, set-based
# and not audited per row (ADR 0022), split by day like record blocks (ADR 0023).
ROUTE_START = Table("fcon.route_start", key=("tenant_id", "id"), changes=False)
DELIVERY = Table("fcon.delivery", key=("tenant_id", "id"), changes=True)
DELIVERY_ATTEMPT = Table("fcon.delivery_attempt", key=("tenant_id", "id"), changes=True)
DELIVERY_BLOCK = Table("fcon.delivery_block", key=("tenant_id", "id"), changes=False)
DELIVERY_ANSWER = Table("fcon.delivery_answer", key=("tenant_id", "id", "created_at"), changes=False)
CROSS_REFERENCE = Table("fcon.cross_reference", key=("tenant_id", "id"), changes=True)
HOLD = Table("fcon.hold", key=("tenant_id", "id"), changes=True)
SET_ASIDE_RECORD = Table("fcon.set_aside_record", key=("tenant_id", "id"), changes=True)
WAITING_RECORD = Table("fcon.waiting_record", key=("tenant_id", "id"), changes=True)
# The changes waiting for approval, as they would be sent (approval-gate; ADR 0049): written and
# deleted set-based, never through the store's helpers, whose audit record would hold the records.
KEPT_CHANGE_BLOCK = Table("fcon.kept_change_block", key=("tenant_id", "id"), changes=False)
DELIVERY_LEDGER = (
    ROUTE_START,
    DELIVERY,
    DELIVERY_ATTEMPT,
    DELIVERY_BLOCK,
    DELIVERY_ANSWER,
    CROSS_REFERENCE,
    HOLD,
    SET_ASIDE_RECORD,
    WAITING_RECORD,
    KEPT_CHANGE_BLOCK,
)

# A lookup pin (route-transforms, design decision 4): the commit of a dataset a delivery's or a read's
# transforms looked up, fixed at the first lookup; its snapshot pin is let go when its owner ends.
LOOKUP_PIN = Table("fcon.lookup_pin", key=("tenant_id", "id"), changes=True)

# A connection's values (connection-secrets, design decision 8): an operator's settings, its
# secrets sealed under FCON_ENCRYPTION_KEY (ADR 0036), never shown, and its tests' outcomes.
CONNECTION_SETTING = Table("fcon.connection_setting", key=("tenant_id", "id"), changes=True)
CONNECTION_SECRET = Table("fcon.connection_secret", key=("tenant_id", "id"), changes=True, secret=frozenset({"sealed"}))
CONNECTION_TEST = Table("fcon.connection_test", key=("tenant_id", "id"), changes=False)
# A test asked for on a connection's page, run by a worker hosting a package that uses it (run-actions,
# design decision 3). A claim token is never shown.
CONNECTION_TEST_REQUEST = Table(
    "fcon.connection_test_request", key=("tenant_id", "id"), changes=True, secret=frozenset({"claim_token"})
)
# A side's OAuth2 sign-in, shared by every worker (oauth2-tokens, design decision 4): its tokens
# sealed (ADR 0036) and its refresh token's keyed hash are never shown.
CONNECTION_TOKEN = Table(
    "fcon.connection_token",
    key=("tenant_id", "id"),
    changes=True,
    secret=frozenset({"access_sealed", "refresh_sealed", "refresh_hash"}),
)
CONNECTIONS = (CONNECTION_SETTING, CONNECTION_SECRET, CONNECTION_TEST, CONNECTION_TEST_REQUEST, CONNECTION_TOKEN)

# Events and readiness (events-and-readiness, design § Tables): the engine's own work, written
# without an audit record (ADR 0030). The inbox is split by day like record blocks (ADR 0023); an
# event id is taken once per dataset, keyed by it (ADR 0038). A readiness period's close by an
# operator is audited. An event's claim token is never shown.
INBOX_EVENT = Table(
    "fcon.inbox_event", key=("tenant_id", "id", "created_at"), changes=True, secret=frozenset({"event_claim_token"})
)
INBOX_EVENT_ID = Table("fcon.inbox_event_id", key=("tenant_id", "dataset_id", "event_id"), changes=True)
# The newest full event sealed per record key, so an older one is never sealed (the owner's choice A, 17-Dec-2026).
INBOX_KEY = Table("fcon.inbox_key", key=("tenant_id", "dataset_id", "key"), changes=True)
READINESS_PERIOD = Table("fcon.readiness_period", key=("tenant_id", "id"), changes=True)
EVENTS_AND_READINESS = (INBOX_EVENT, INBOX_EVENT_ID, INBOX_KEY, READINESS_PERIOD)

# The package registry (package-registry, design decision 4; ADR 0045). A stored file's chunks hold its
# bytes: written set-based, never audited, so the audit log never holds a file's contents. An index's
# password is sealed under FCON_ENCRYPTION_KEY (ADR 0036) and never shown.
STORED_FILE = Table("fcon.stored_file", key=("tenant_id", "sha256"), changes=True)
STORED_FILE_CHUNK = Table("fcon.stored_file_chunk", key=("tenant_id", "sha256", "number"), changes=False)
PACKAGE = Table("fcon.package", key=("tenant_id", "id"), changes=False)
PUBLISHED_VERSION = Table("fcon.published_version", key=("tenant_id", "id"), changes=True)
PACKAGE_LIBRARY = Table("fcon.package_library", key=("tenant_id", "sha256"), changes=False)
PUBLISHED_VERSION_LIBRARY = Table(
    "fcon.published_version_library", key=("tenant_id", "version_id", "library_sha256"), changes=False
)
PACKAGE_INDEX = Table("fcon.package_index", key=("tenant_id", "id"), changes=True, secret=frozenset({"password"}))
REGISTRY_LIMIT = Table("fcon.registry_limit", key=("tenant_id",), changes=True)
# A publish that passed the rate check, counted by the rate (review round 1).
PUBLISH_ATTEMPT = Table("fcon.publish_attempt", key=("tenant_id", "id"), changes=False)
# An install of a version, claimed by a worker (package-install, design decision 2). A claim token is
# never shown; nor is the load check's answer, up to 1 MB, which the catalog it records holds.
INSTALL_REQUEST = Table(
    "fcon.install_request", key=("tenant_id", "id"), changes=True, secret=frozenset({"claim_token", "answer"})
)
# A package's switched-on version and its switch in progress (package-switch, design decision 1).
PACKAGE_STATE = Table("fcon.package_state", key=("tenant_id", "id"), changes=True)
REGISTRY = (
    STORED_FILE,
    STORED_FILE_CHUNK,
    PACKAGE,
    PUBLISHED_VERSION,
    PACKAGE_LIBRARY,
    PUBLISHED_VERSION_LIBRARY,
    PACKAGE_INDEX,
    REGISTRY_LIMIT,
    PUBLISH_ATTEMPT,
    INSTALL_REQUEST,
    PACKAGE_STATE,
)
# The time each dataset's source said it closed through (`Block(closed_through=...)`), moved only
# forward when a read saying it seals, through the store's helpers, audited (webhooks decision 7).
DATASET_CLOSURE = Table("fcon.dataset_closure", key=("tenant_id", "dataset_id"), changes=True)

# Call budgets (call-budgets, design decisions 2 and 3): an operator's limits, written through the
# store's helpers and audited; each window's calls, written by fcon_server.budgets alone, stamped
# and not audited (ADR 0048).
BUDGET = Table("fcon.budget", key=("tenant_id", "id"), changes=True)
BUDGET_WINDOW = Table("fcon.budget_window", key=("tenant_id", "id"), changes=True)

# Sync by id (sync-by-id, design § Data; ADR 0060): a sync an operator asked for and the routes it
# ticks, and the keys of a forced delivery. Their rows never change; written through the store's
# helpers, audited, so the audit log keeps who asked for which ids.
SYNC_REQUEST = Table("fcon.sync_request", key=("tenant_id", "id"), changes=False)
SYNC_ROUTE = Table("fcon.sync_route", key=("tenant_id", "id"), changes=False)
FORCED_RECORD = Table("fcon.forced_record", key=("tenant_id", "id"), changes=False)
SYNCING = (SYNC_REQUEST, SYNC_ROUTE, FORCED_RECORD)

# The tables whose rows the engine adds as its own work, without an audit record (ADR 0030): its
# runs and tasks, and the readiness periods its checks make (events-and-readiness, decision 6).
ENGINE_WORK = (*ENGINE, READINESS_PERIOD)

# No table, but a name in the audit log: a run of `fcon secrets reseal` is recorded once against the key
# secrets are sealed under, not once per row (ADR 0051).
ENCRYPTION_KEY = Table("fcon.encryption_key", key=("tenant_id",), changes=True)

TABLES = (
    TENANT,
    USER,
    SESSION,
    SIGN_IN_ATTEMPT,
    PACKAGE_VERSION,
    CATALOG_ENTRY,
    CATALOG_DEFINITION,
    OPERATOR_SETTING,
    CONNECTOR_PACKAGE_USE,
    *STORED_DATA,
    *ENGINE,
    TASK_LOG_LINE,
    WORKER,
    API_TOKEN,
    *DELIVERY_LEDGER,
    LOOKUP_PIN,
    *CONNECTIONS,
    *EVENTS_AND_READINESS,
    DATASET_CLOSURE,
    BUDGET,
    BUDGET_WINDOW,
    *REGISTRY,
    *SYNCING,
)
