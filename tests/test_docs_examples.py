"""The documentation's examples, each run as the page that shows it says (issue 233, ADR 0069).

A page includes the example's file, so a reader sees exactly the code these tests ran. Each runs in a new
project, as getting started has a developer make one.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parent.parent / "docs" / "examples"


def fcon(folder: Path, *arguments: str) -> str:
    """Runs `fcon <arguments>` in `folder`, which must succeed; gives what it said."""
    # No coverage of the command's own process: the example's folder is not the product's code.
    environment = {name: value for name, value in os.environ.items() if not name.startswith("COV")}
    done = subprocess.run(
        [sys.executable, "-m", "fcon_cli", *arguments],
        cwd=folder,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """The project of getting started's first step."""
    fcon(tmp_path, "new", "flow", "orders-sync", "--package", "shop-flows")
    return tmp_path


def put(project: Path, example: str, file: str) -> None:
    """Puts an example in place of a file of the project that `fcon new flow` made."""
    assert (project / file).is_file()
    (project / file).write_text((EXAMPLES / example).read_text(encoding="utf-8"), encoding="utf-8")


def test_the_first_flow_passes_its_check_and_its_tests(project: Path):
    put(project, "first_flow.py", "src/shop_flows/orders_sync.py")
    put(project, "first_flow_test.py", "tests/test_orders_sync.py")
    assert "the check passes." in fcon(project, "check")
    assert "the tests pass: 2 tests." in fcon(project, "test")


def test_the_dataset_with_three_triggers_passes_the_check(project: Path):
    put(project, "several_triggers.py", "src/shop_flows/orders_sync.py")
    assert "the check passes" in fcon(project, "check")
