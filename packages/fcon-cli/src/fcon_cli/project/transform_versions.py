"""The check's warning for a dataset transform changed without a new `transform_version` (design decision 6).

Stored records are made again only when a dataset's `transform_version` is raised. The check
compares each dataset transform's fingerprint (a hash of its parsed code, kept in the catalog)
with the newest catalog `fcon build` wrote in `dist/`: changed code under the same version is a
warning. With no earlier build, or one whose catalog cannot be read, it says nothing. Route
transforms take no version: nothing they make is stored.
"""

import json
from pathlib import Path
from typing import cast

from fcon_cli.problems import Level
from fcon_cli.project.findings import Finding
from fcon_cli.project.layout import Project
from fcon_sdk import Declarations, catalog_definitions

type Item = dict[str, object]


def _datasets(catalog: object) -> dict[str, Item]:
    """The catalog's dataset items by their full name; raises `KeyError` or `TypeError` for a catalog of another form."""
    return {cast(str, each["name"]): each for each in cast(list[Item], cast(Item, catalog)["datasets"])}


def _last_built(project: Project) -> dict[str, Item]:
    """The datasets of the newest catalog in the project's `dist/`; none when there is no build or it cannot be read."""
    built = sorted(
        (project.root / "dist").glob(f"{project.package}-*.catalog.json"), key=lambda path: path.stat().st_mtime
    )
    if not built:
        return {}
    try:
        return _datasets(json.loads(Path(built[-1]).read_text(encoding="utf-8")))
    except OSError, ValueError, KeyError, TypeError:
        return {}


def transform_findings(project: Project, declared: Declarations) -> list[Finding]:
    """A warning for each dataset whose transforms changed since the last build while its transform version did not."""
    before = _last_built(project)
    now = catalog_definitions(declared, package=project.package, version=project.version)
    findings: list[Finding] = []
    for dataset, local in zip(_datasets(now).values(), declared.datasets, strict=True):
        earlier = before.get(cast(str, dataset["name"]), {})
        if (
            earlier.get("transform_version") == dataset["transform_version"]
            and "transform_fingerprints" in earlier
            and earlier["transform_fingerprints"] != dataset["transform_fingerprints"]
        ):
            findings.append(
                Finding(
                    Level.WARNING,
                    "transform-changed-same-version",
                    f"dataset {local.name}",
                    "the transform changed but its transform_version did not, so stored records are not made again",
                    "If the change should remake stored records, raise the dataset's transform_version.",
                )
            )
    return findings
