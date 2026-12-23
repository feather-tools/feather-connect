"""A package's state in words, and a version no worker hosts, as the command and the pages say them (packages-flows-workers-pages, decision 5)."""

import pytest

from fcon_server.registry.state_words import StateWords, state_words
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.listing import unhosted_words


@pytest.mark.parametrize(
    ("state", "live_withdrawn", "said"),
    [
        ("none", False, ()),
        ("switching", False, (StateWords("switching", "switching to 1.3"),)),
        ("failed", False, (StateWords("failed", "failed to switch to 1.3", "no free host slot"),)),
        (
            "switching",
            True,
            (StateWords("withdrawn", "running a withdrawn version"), StateWords("switching", "switching to 1.3")),
        ),
    ],
    ids=["none", "switching", "failed", "withdrawn-and-switching"],
)
def test_a_package_s_state_in_words(state: str, live_withdrawn: bool, said: tuple[StateWords, ...]):
    assert state_words(state=state, target="1.3", last_error="no free host slot", live_withdrawn=live_withdrawn) == said


def test_a_version_no_worker_hosts_in_words():
    assert unhosted_words(Hosted("orders", "1.0")) == "no worker hosts orders 1.0, which waiting work needs"
