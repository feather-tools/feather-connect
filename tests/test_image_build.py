"""The image build reaches every workspace member's metadata (Dockerfile, ADR 0015).

`uv sync --locked` in the Dockerfile needs each member's pyproject.toml and README.md, or the
lock file no longer matches the workspace and the build fails. The Dockerfile copies them one
package at a time and .dockerignore lets only what it allows through, so a new member must be
added to both; these tests name the one that was not.
"""

import tomllib
from pathlib import Path, PurePosixPath

import pytest

WORKSPACE = Path(__file__).parents[1]
METADATA = ("pyproject.toml", "README.md")  # what `uv sync --locked` reads of each member


def members() -> list[str]:
    """Each workspace member's folder, relative to the checkout, from the root pyproject.toml's globs."""
    pyproject = tomllib.loads((WORKSPACE / "pyproject.toml").read_text(encoding="utf-8"))
    globs = pyproject["tool"]["uv"]["workspace"]["members"]
    found = {
        folder.relative_to(WORKSPACE).as_posix()
        for each in globs
        for folder in WORKSPACE.glob(each)
        if (folder / "pyproject.toml").is_file()
    }
    return sorted(found)


def test_the_workspace_has_members():
    assert "packages/fcon-sdk" in members()


@pytest.mark.parametrize("member", members())
def test_the_dockerfile_copies_each_members_metadata(member: str):
    copies = [
        line for line in (WORKSPACE / "Dockerfile").read_text(encoding="utf-8").splitlines() if line.startswith("COPY ")
    ]

    for name in METADATA:
        assert any(f" {member}/{name} " in line for line in copies), f"no COPY of {member}/{name} in the Dockerfile"


@pytest.mark.parametrize("member", members())
def test_dockerignore_lets_each_members_metadata_through(member: str):
    lines = (WORKSPACE / ".dockerignore").read_text(encoding="utf-8").splitlines()
    allowed = [line.removeprefix("!") for line in lines if line.startswith("!")]

    for name in METADATA:
        path = PurePosixPath(member, name)  # full_match's `*` stays within a folder, as .dockerignore's does
        assert any(path.full_match(pattern) for pattern in allowed), f".dockerignore keeps out {path}"
