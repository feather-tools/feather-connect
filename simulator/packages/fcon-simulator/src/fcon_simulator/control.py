"""The control service: what the control page and the control API do, in one place (design decision 6).

Both edges hand it what a person or a test sent, as a mapping (a form's text or a JSON body's
values); it checks each value (Threats: limits on input), changes the system's state, and starts
or stops automatic mode's timer. A value it cannot take is a Refusal saying what is wrong.
"""

from collections.abc import Mapping

from fcon_simulator.automatic import AutomaticTimers, make_round
from fcon_simulator.entries import Entry, NotFound, Refusal, whole_number
from fcon_simulator.state import Mix, Setting, SystemState

MAX_ROUNDS = 1000  # rounds made at once through the API


class Control:
    """Every running simulated system's state, and the changes the control page and API make to it."""

    def __init__(self, states: Mapping[str, SystemState]) -> None:
        self.states = dict(states)
        self.timers = AutomaticTimers()

    def systems(self) -> list[SystemState]:
        """The running systems' states, in the order they were started."""
        return list(self.states.values())

    def state(self, name: str) -> SystemState:
        """The state of the running system called `name`, or NotFound naming the running ones."""
        state = self.states.get(name)
        if state is None:
            running = ", ".join(self.states)
            raise NotFound(f"No simulated system {name!r} is running: the running ones are {running}.")
        return state

    def set_mode(self, name: str, values: Mapping[str, object]) -> SystemState:
        """Manual or automatic mode, with the mix given (what is not given stays); starts or stops the timer."""
        state = self.state(name)
        mode = values.get("mode")
        if mode not in ("manual", "automatic"):
            raise Refusal(f"The mode is manual or automatic, not {mode!r}.", "mode")
        mix = _mix(values, state.mix)
        state.set_mode(mode, mix)
        if mode == "automatic":
            self.timers.start(state)
        else:
            self.timers.stop(name)
        return state

    def make_rounds(self, name: str, values: Mapping[str, object]) -> SystemState:
        """Make the rounds of automatic changes `values` asks for now, with the mix set, whatever the mode."""
        state = self.state(name)
        rounds = _whole(values, "rounds", "The rounds", 0)
        if not 1 <= rounds <= MAX_ROUNDS:
            raise Refusal(f"The rounds must be from 1 to {MAX_ROUNDS}, not {rounds}.", "rounds")
        for _ in range(rounds):
            make_round(state)
        return state

    def set_scenario(self, name: str, scenario: str, values: Mapping[str, object]) -> SystemState:
        """Switch a failure scenario on or off, for the share of calls given (else the share it had).

        On counts as switched on each time, even when it was on (SystemState.set_scenario).
        """
        state = self.state(name)
        state.set_scenario(scenario, _scenario_setting(state, scenario, values))
        return state

    def set_scenarios(self, name: str, values: Mapping[str, Mapping[str, object]]) -> SystemState:
        """Switch each failure scenario `values` names on or off; every setting is checked before any is set.

        Only one that was off counts as switched on (SystemState.set_scenarios): saving the
        scenarios form again switches nothing on. A refusal names the value as
        `<setting>-<scenario>` (`share-failed-call`), as the scenarios form does.
        """
        state = self.state(name)
        settings = {scenario: _scenario_setting(state, scenario, given) for scenario, given in values.items()}
        state.set_scenarios(settings)
        return state

    def set_every_scenario(self, name: str, values: Mapping[str, object]) -> SystemState:
        """Switch every failure scenario on or off, or give each the same share, or both (All on, All off, Share for all).

        What `values` leaves out stays as each scenario has it; giving neither is refused. A refusal
        names the value given (`on` or `share`), not one scenario's.
        """
        state = self.state(name)
        if "on" not in values and "share" not in values:
            raise Refusal("Say whether to switch every failure scenario on or off (on), or the share for all (share).")
        every = {
            scenario.name: {
                "on": values.get("on", state.setting(scenario.name).on),
                "share": values.get("share", state.setting(scenario.name).share),
            }
            for scenario in state.scenarios
        }
        try:
            return self.set_scenarios(name, every)
        except Refusal as refusal:
            raise Refusal(str(refusal), (refusal.field or "").split("-", 1)[0]) from None

    def set_flaky(self, name: str, values: Mapping[str, object]) -> SystemState:
        """Switch the system's flaky calls on or off (`on`): off, none of its failure scenarios applies."""
        state = self.state(name)
        on = values.get("on")
        if not isinstance(on, bool):
            raise Refusal(f"On must be true or false, not {on!r}.", "on")
        state.set_flaky(on)
        return state

    def add_entry(self, name: str, kind: str, values: Mapping[str, object]) -> Entry:
        """Add an entry of `kind` to the system called `name`."""
        return self.state(name).add(kind, values)

    def change_entry(self, name: str, kind: str, key: str, values: Mapping[str, object]) -> Entry:
        """Change the entry of `kind` whose key is `key`."""
        return self.state(name).change(kind, key, values)

    def delete_entry(self, name: str, kind: str, key: str) -> None:
        """Delete the entry of `kind` whose key is `key`."""
        self.state(name).delete(kind, key)

    def reset(self, name: str, values: Mapping[str, object]) -> SystemState:
        """Reset the system to its starting set, from the seed given or the app's; stops automatic mode."""
        state = self.state(name)
        seed = _whole(values, "seed", "The seed", state.default_seed)
        self.timers.stop(name)
        state.reset(seed)
        return state


def _scenario_setting(state: SystemState, scenario: str, values: Mapping[str, object]) -> Setting:
    """The setting `values` give the scenario called `scenario`; a refusal names the value with the scenario."""
    before = state.setting(scenario)
    try:
        return _setting(before, values)
    except Refusal as refusal:
        raise Refusal(str(refusal), f"{refusal.field}-{scenario}") from None


def _setting(before: Setting, values: Mapping[str, object]) -> Setting:
    """A failure scenario's setting from `values`: on or off, and the share given (else the one `before` had)."""
    on = values.get("on")
    if not isinstance(on, bool):
        raise Refusal(f"On must be true or false, not {on!r}.", "on")
    return Setting(on=on, share=_whole(values, "share", "The share", before.share))


def _mix(values: Mapping[str, object], current: Mix) -> Mix:
    """Automatic mode's mix from `values`, each setting not given kept from `current`."""
    return Mix(
        interval_seconds=_seconds(values, "interval_seconds", "The interval", current.interval_seconds),
        adds=_whole(values, "adds", "The adds per round", current.adds),
        changes=_whole(values, "changes", "The changes per round", current.changes),
        deletes=_whole(values, "deletes", "The deletes per round", current.deletes),
    )


def _whole(values: Mapping[str, object], name: str, label: str, default: int) -> int:
    """The whole number `values` give for `name` (a JSON number or a form's text), else `default`."""
    value = values.get(name, default)
    number = whole_number(value)
    if number is None:
        raise Refusal(f"{label} must be a whole number, not {value!r}.", name)
    return number


def _seconds(values: Mapping[str, object], name: str, label: str, default: float) -> float:
    """The number of seconds `values` give for `name` (a JSON number or a form's text), else `default`.

    A JSON whole number too large for a float is refused, not left to fail in `float()`.
    """
    value = values.get(name, default)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(value)
        except OverflowError:
            raise Refusal(f"{label} must be a number of seconds, not a number that large.", name) from None
    if isinstance(value, str) and _is_number(value):
        return float(value)
    raise Refusal(f"{label} must be a number of seconds, not {value!r}.", name)


def _is_number(text: str) -> bool:
    """Whether `text` reads as a number ("2.5")."""
    try:
        float(text)
    except ValueError:
        return False
    return True
