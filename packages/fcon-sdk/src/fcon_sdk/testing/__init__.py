"""The test kit: what a flow's tests and a connector's tests use (R1.6; #49 point 6).

Memory sources and destinations and their faults (`memory`), the connector kit's checks
(`connector_kit`), the shared contract scenarios (`contract`), and the pytest fixtures
(`plugin`, turned on in a project's `conftest.py`). The engine itself is `fcon_sdk.engine`; its
clock and result types are named here too, so a test imports one module.
"""

from fcon_sdk.engine import ControlledClock, EngineSettings, Killed, MemoryEngine, RunResult
from fcon_sdk.testing.connector_kit import (
    KitFailure,
    check_current,
    check_fetch,
    check_resend_after_crash,
    check_resend_after_retry,
    check_source_resumes,
)
from fcon_sdk.testing.memory import (
    Faults,
    FetchingMemorySource,
    MemoryDestination,
    MemorySource,
    RecordingDestination,
    SearchFirstDestination,
)

__all__ = [
    "ControlledClock",
    "EngineSettings",
    "Faults",
    "FetchingMemorySource",
    "Killed",
    "KitFailure",
    "MemoryDestination",
    "MemoryEngine",
    "MemorySource",
    "RecordingDestination",
    "RunResult",
    "SearchFirstDestination",
    "check_current",
    "check_fetch",
    "check_resend_after_crash",
    "check_resend_after_retry",
    "check_source_resumes",
]
