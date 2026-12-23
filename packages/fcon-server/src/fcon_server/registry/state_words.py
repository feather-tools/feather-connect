"""A package's state in words, for `fcon packages` and the dashboard's Packages pages.

One place, so the command and the pages say the same (packages-flows-workers-pages, design
decision 5). It takes the state's own facts, so the command, which has them from the API's
answer, needs nothing else of the registry.
"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class StateWords:
    """One thing to know of a package: which kind it is, what it says, and a failed switch's last error."""

    kind: Literal["withdrawn", "switching", "failed"]
    text: str
    error: str | None = None


def state_words(
    *, state: str, target: str | None, last_error: str | None, live_withdrawn: bool
) -> tuple[StateWords, ...]:
    """What a package's state says: it runs a withdrawn version, its switch in progress, its failed switch; none for neither."""
    said: list[StateWords] = []
    if live_withdrawn:
        said.append(StateWords("withdrawn", "running a withdrawn version"))
    if state == "switching":
        said.append(StateWords("switching", f"switching to {target}"))
    elif state == "failed":
        said.append(StateWords("failed", f"failed to switch to {target}", last_error))
    return tuple(said)
