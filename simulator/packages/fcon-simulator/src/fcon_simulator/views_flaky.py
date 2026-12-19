"""What the Flaky tab of a system's card shows: its failure scenarios, computed so the template only prints them.

The bar on top holds the system's flaky calls switch (off: none of its scenarios applies, each
keeping its setting), All on, All off, and one share for all. Under it, a knob per scenario (its
switch, its label, what it does, its share), grouped: the ones every system has, then the
system's own; one Save sets them all. A refused form shows its problem beside it (tables.Problem).
"""

from collections import Counter
from dataclasses import dataclass

from fcon_simulator.scenarios import COMMON_SCENARIOS, Scenario
from fcon_simulator.state import SystemState
from fcon_simulator.tables import Input, Problem

DEFAULT_SHARE = 100  # the share for all when the scenarios hold no share most of them share


@dataclass(frozen=True)
class Knob:
    """A failure scenario's row in the Flaky tab: its switch (a checkbox), what it does, and its share."""

    name: str
    label: str
    description: str
    on: bool
    checkbox: Input
    share: Input


@dataclass(frozen=True)
class KnobGroup:
    """A heading of the Flaky tab and the knobs under it."""

    title: str
    knobs: tuple[Knob, ...]


@dataclass(frozen=True)
class FlakyView:
    """The Flaky tab: the switch and the forms of its top bar, the groups of knobs, and where each form posts.

    `query` is the page's query, added to each form's address so its answer shows the same tabs.
    """

    switch_on: bool
    switch_to: str  # what the flaky calls switch sends: "false" while on, "true" while off
    switch_id: str
    share_for_all: Input
    groups: tuple[KnobGroup, ...]
    flaky_action: str
    every_action: str
    scenarios_action: str
    flaky_problem: str | None
    flaky_problem_id: str
    scenarios_problem: str | None
    scenarios_problem_id: str


def in_effect_count(state: SystemState) -> int:
    """How many of the system's failure scenarios are in effect now: none while its flaky calls are off."""
    return sum(1 for scenario in state.scenarios if state.in_effect(scenario.name).on)


def flaky_view(state: SystemState, query: str, problem: Problem | None) -> FlakyView:
    """The Flaky tab of the system's card, its forms posting with the page's `query`."""
    name = state.system.name
    own = problem if problem is not None and problem.system == name else None
    flaky_problem_id = f"{name}-flaky-problem"
    scenarios_problem_id = f"{name}-scenarios-problem"
    groups = (
        KnobGroup("Every system", tuple(_knob(state, one, own) for one in COMMON_SCENARIOS)),
        KnobGroup("This system only", tuple(_knob(state, one, own) for one in state.system.scenarios)),
    )
    return FlakyView(
        switch_on=state.flaky,
        switch_to="false" if state.flaky else "true",
        switch_id=f"{name}-flaky-calls",
        share_for_all=Input(
            f"{name}-share-for-all",
            "share",
            "Share for all",
            _typed(own, "flaky", "share", str(_share_most_have(state))),
            flaky_problem_id if own is not None and (own.form, own.field_name) == ("flaky", "share") else None,
            "numeric",
        ),
        groups=tuple(group for group in groups if group.knobs),
        flaky_action=f"/control/{name}/flaky{query}",
        every_action=f"/control/{name}/scenarios/every{query}",
        scenarios_action=f"/control/{name}/scenarios{query}",
        flaky_problem=own.message if own is not None and own.form == "flaky" else None,
        flaky_problem_id=flaky_problem_id,
        scenarios_problem=own.message if own is not None and own.form == "scenarios" else None,
        scenarios_problem_id=scenarios_problem_id,
    )


def _share_most_have(state: SystemState) -> int:
    """The share most of the system's scenarios have, the one the share for all starts at (DEFAULT_SHARE on a tie)."""
    shares = Counter(state.setting(scenario.name).share for scenario in state.scenarios)
    (share, count), *rest = shares.most_common()
    return share if not rest or rest[0][1] < count else DEFAULT_SHARE


def _knob(state: SystemState, scenario: Scenario, problem: Problem | None) -> Knob:
    """A failure scenario's knob: its checkbox and its share, what was typed when the form was refused."""
    system = state.system.name
    setting = state.setting(scenario.name)
    share_name = f"share-{scenario.name}"
    tied = problem is not None and (problem.form, problem.field_name) == ("scenarios", share_name)
    return Knob(
        name=scenario.name,
        label=scenario.label,
        description=scenario.description,
        on=setting.on,
        checkbox=Input(f"{system}-on-{scenario.name}", "on", scenario.label, scenario.name),
        share=Input(
            f"{system}-share-{scenario.name}",
            share_name,
            f"Share of calls for {scenario.label}, per cent",
            _typed(problem, "scenarios", share_name, str(setting.share)),
            f"{system}-scenarios-problem" if tied else None,
            "numeric",
        ),
    )


def _typed(problem: Problem | None, form: str, name: str, value: str) -> str:
    """What was typed in the field `name` of `form` when it was refused, else `value`."""
    if problem is None or problem.form != form:
        return value
    return problem.typed.get(name, value)
