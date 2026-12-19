"""The simulated systems installed, found through their entry points (design decision 2, ADR 0040).

Each simulated system, a module of this package, is listed by a function returning its `SimulatedSystem` in the entry point group
`fcon_simulator.systems`; installing the package is the one step. `FCON_SIMULATOR_SYSTEMS` picks
which of them run.
"""

from collections.abc import Callable, Mapping
from importlib.metadata import entry_points

from fcon_simulator.settings import SettingsError
from fcon_simulator.system import SimulatedSystem

GROUP = "fcon_simulator.systems"


def installed_systems() -> dict[str, SimulatedSystem]:
    """Every installed simulated system, by its name."""
    found: dict[str, SimulatedSystem] = {}
    for entry_point in entry_points(group=GROUP):
        make: Callable[[], SimulatedSystem] = entry_point.load()
        system = make()
        found[system.name] = system
    return found


def pick_systems(installed: Mapping[str, SimulatedSystem], names: tuple[str, ...] | None) -> list[SimulatedSystem]:
    """The systems `names` lists, in its order (every installed one when None); an unknown name is refused."""
    if names is None:
        return list(installed.values())
    unknown = [name for name in names if name not in installed]
    if unknown:
        raise SettingsError(
            f"FCON_SIMULATOR_SYSTEMS names {', '.join(unknown)}, which is not installed.",
            f"Name some of the installed systems ({', '.join(sorted(installed))}), or unset it to run them all.",
        )
    return [installed[name] for name in names]
