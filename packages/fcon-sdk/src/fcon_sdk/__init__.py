"""Feather Connect's flow library, `import fcon_sdk as fc`: the SDK contract a flow is written against (#49).

Declarations (`Dataset`, `Flow`, `Route`, a table of `Slices`, what a flow waits for: `Ready`, `Delivered`,
what of a route waits for a person: `Approval`, `Rule`, `MassDelete`, and what shows it to them: `Review`), how change is found and how a dataset is split, the
connector base classes, the types that cross the contract, settings and secrets, reading a
package's declarations and writing its catalog, and the contract's version. The shared core
the hub runs (`fcon_sdk.core`) is imported by name. The library imports neither the server nor
the command line (ADR 0002).
"""

from fcon_sdk.approval import Approval, MassDelete, Rule
from fcon_sdk.catalog import catalog_definitions, write_catalog
from fcon_sdk.change_detection import Compare, Cursor, Events, Full
from fcon_sdk.changes import Block, Change, ChangeBlock, Fail, Outcome, Outcomes, Retry, SourceChange
from fcon_sdk.connectors import CheckNote, Context, Destination, Lookup, Source, implements
from fcon_sdk.contract import CONTRACT, SUPPORTED_CONTRACTS, check_contract
from fcon_sdk.declarations import Dataset, Delivered, Flow, ParentRoute, Ready, Route, Slice, Slices
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.partitioning import ByDay, ByKeyHash, ByMonth, ByValue
from fcon_sdk.reading import Declarations, import_declarations, read_declarations
from fcon_sdk.review import Review
from fcon_sdk.settings import Layer, Resolved, Secret, Settings
from fcon_sdk.values import Delete, Deleted, Partition, Position, Skip, SkipType

__all__ = [
    "CONTRACT",
    "SUPPORTED_CONTRACTS",
    "Approval",
    "Block",
    "ByDay",
    "ByKeyHash",
    "ByMonth",
    "ByValue",
    "Change",
    "ChangeBlock",
    "CheckNote",
    "Compare",
    "Context",
    "Cursor",
    "Dataset",
    "Declarations",
    "Delete",
    "Deleted",
    "Delivered",
    "Destination",
    "Events",
    "Fail",
    "Flow",
    "FlowCodeError",
    "Full",
    "Layer",
    "Lookup",
    "MassDelete",
    "Outcome",
    "Outcomes",
    "ParentRoute",
    "Partition",
    "Position",
    "Ready",
    "Resolved",
    "Retry",
    "Review",
    "Route",
    "Rule",
    "Secret",
    "Settings",
    "Skip",
    "SkipType",
    "Slice",
    "Slices",
    "Source",
    "SourceChange",
    "catalog_definitions",
    "check_contract",
    "implements",
    "import_declarations",
    "read_declarations",
    "write_catalog",
]
