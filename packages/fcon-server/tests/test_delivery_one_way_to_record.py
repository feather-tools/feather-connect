"""Every sender takes a block's changes from `sending.block_changes` and records it through `recording.block_done`.

The stale-copy check is in the first; the second, which every sender tells what it sent, replaces
the route's older set-aside and waiting records of a key it sent but nothing went out for (#207):
a sender that went round either would let an older copy overwrite a newer one, or leave a resend
able to bring back a record a newer delete removed. These tests read the code itself, so a new sender (or a new way to
write the route's cross-references) that goes round them fails here.
"""

import ast
from pathlib import Path

import fcon_cli
import fcon_server

SOURCES = [Path(fcon_server.__file__).parent, Path(fcon_cli.__file__).parent]


def calls_in(path: Path) -> set[str]:
    """The dotted names the module calls, such as `recording.block_done` or `outgoing.change_block`."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            function = node.func
            if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
                found.add(f"{function.value.id}.{function.attr}")
            elif isinstance(function, ast.Name):
                found.add(function.id)
    return found


def modules() -> list[Path]:
    return [path for source in SOURCES for path in source.rglob("*.py")]


def test_every_module_that_builds_a_block_for_a_destination_takes_its_changes_checked_and_records_it_in_one_place():
    senders = [path for path in modules() if "outgoing.change_block" in calls_in(path)]

    assert senders, "no sender found: the test no longer reads the code it guards"
    for path in senders:
        calls = calls_in(path)
        assert {"sending.block_changes", "recording.block_done"} <= calls, (
            f"{path.name} builds a block for a destination without taking its changes from sending.block_changes"
            " and recording it through recording.block_done"
        )


def block_done_calls(path: Path) -> list[ast.Call]:
    """The module's calls of `recording.block_done`."""
    return [
        node
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and f"{node.func.value.id}.{node.func.attr}" == "recording.block_done"
    ]


def test_every_sender_tells_the_recording_what_it_sent_so_a_change_no_answer_came_for_replaces_older_records():
    calls = [(path.name, call) for path in modules() for call in block_done_calls(path)]

    assert calls, "no call found: the test no longer reads the code it guards"
    for name, call in calls:
        assert "sent" in {keyword.arg for keyword in call.keywords}, f"{name} records a block without sent="


def test_a_block_of_changes_is_made_only_by_the_stale_copy_check():
    makers = [path.name for path in modules() if "BlockOfChanges" in calls_in(path)]

    assert makers == ["sending.py"]


def test_the_routes_cross_references_are_added_only_where_a_block_is_recorded():
    """`resending` corrects a destination id and `operating` undoes a reverse; only `recording` adds them."""
    adders = [path.name for path in modules() if "INSERT INTO fcon.cross_reference" in path.read_text(encoding="utf-8")]

    assert adders == ["recording.py"]
