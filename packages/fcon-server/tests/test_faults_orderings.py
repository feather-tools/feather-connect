"""Fault test 10 (newest-version-wins, design § "The fault tests that prove it"): random orderings from printed seeds.

Each seed draws a story over three orders: the shop changes, deletes and makes them again, their
events come, event seals run, and comparisons list, held back while the rest goes on, then seal.
After every step the copies the hub held of each order, and the times it held none, came in the
order the shop had them: none went back to an earlier copy, and no delete came back after a newer
copy. Once all is quiet no work is left over, and with every order's event come, the hub holds
what the shop has. A few seeds run by default, in well under a minute;
FCON_FAULT_SEEDS=1000 runs a thousand, and FCON_FAULT_SEED=<n> the one a failure printed.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fault_kit import Background, Hub, open_hub, order, seeds

from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

KEYS = (1, 2, 3)
STEPS = 12  # steps of each story


@dataclass
class Story:
    """One random story: the hub, the seed's choices, the shop's copies of each order so far, and an open comparison."""

    hub: Hub
    rng: random.Random
    turn: int = 0
    # what the shop had of each order, in order: a copy's turn, or None once deleted
    had: dict[int, list[int | None]] = field(default_factory=dict[int, list[int | None]])
    reading: Background | None = None

    def change(self) -> None:
        """The shop changes an order, or deletes it, or makes it again: each copy says the turn it was made in."""
        key = self.rng.choice(KEYS)
        self.turn += 1
        holds = self.hub.shop.holds()
        if str(key) in holds and self.rng.random() < 0.25:
            del holds[str(key)]
            self.had.setdefault(key, []).append(None)
        else:
            holds[str(key)] = order(key, "on", turn=self.turn)
            self.had.setdefault(key, []).append(self.turn)
        self.hub.shop.has(holds)

    def event(self) -> None:
        """An order's event comes."""
        self.hub.push(self.rng.choice(KEYS))

    def event_seal(self) -> None:
        """The slice's event seal runs, if one is there to run."""
        claimed = self.hub.claimed(["seal"])
        if claimed is not None:
            self.hub.workers[0].run(claimed)

    def comparison(self) -> None:
        """A comparison starts, its list held back once asked; or the open one's list answers and it is sealed."""
        if self.reading is None:
            asked = len(self.hub.shop.asked("list"))
            self.hub.start_comparison()
            self.hub.run_next(self.hub.workers[0], "plan")
            if self.hub.task_states("read")[-1:] != ["queued"]:
                return  # its plan comes back later
            self.reading = self.hub.background(lambda: self.hub.run_next(self.hub.worker(), "read"))
            self.hub.shop.wait_asked("list", asked + 1)
        else:
            self.hub.shop.let_go("list", len(self.hub.shop.asked("list")))
            self.reading.join()
            self.reading = None
            self.hub.run_next(self.hub.workers[0], "seal")

    def check(self) -> None:
        """What the hub held of each order, copies and deletes, came in the order the shop had them."""
        for key in KEYS:
            held = [None if each is None else each["turn"] for each in self.hub.history(key)]
            assert in_shops_order(held, self.had.get(key, [])), (
                f"order {key} went back: held {held}, had {self.had.get(key)}"
            )


def in_shops_order(held: list[int | None], had: list[int | None]) -> bool:
    """Whether `held` follows `had` in its order: each copy at a later place, each None at a delete after the last one held.

    A None before any copy is the time the hub held nothing yet.
    """
    place = -1
    for each in held:
        later = [at for at in range(place + 1, len(had)) if had[at] == each]
        if each is None and place == -1:
            continue
        if not later:
            return False
        place = later[0]
    return True


def told(story: Story) -> None:
    """Runs the story's steps, checked after each, then lets everything go, brings every order's event, and runs all work."""
    steps = [story.change, story.event, story.event_seal, story.comparison]
    for _ in range(STEPS):
        story.rng.choice(steps)()
        story.check()
    if story.reading is not None:
        story.comparison()
    story.hub.shop.let_all_go()
    story.hub.run_until_quiet(story.hub.workers[0])
    assert story.hub.outstanding() == {}, "work left over before every order's event came"
    story.hub.push(*KEYS)
    story.hub.run_until_quiet(story.hub.workers[0])
    story.check()


def test_10_random_orderings_never_take_an_order_back_and_end_holding_what_the_shop_has(
    store: Store, store_source: ConnectionSource, new_tenant: Callable[[], Context], database_url: str, tmp_path: Path
):
    for seed in seeds():
        print(f"fault test 10: seed {seed}")
        with open_hub(store, store_source, new_tenant(), database_url, tmp_path / str(seed)) as hub:
            hub.shop.hold("list")
            hub.worker()
            story = Story(hub, random.Random(seed))  # noqa: S311  # a story, not a secret
            told(story)
            shop = hub.shop.holds()
            assert {key: hub.kept(key) for key in KEYS} == {key: shop.get(str(key)) for key in KEYS}, f"seed {seed}"
