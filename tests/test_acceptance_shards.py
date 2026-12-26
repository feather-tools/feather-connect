"""`scripts/acceptance_shards.py`: the acceptance suite's features shared out among parallel CI jobs (#152)."""

import json
from pathlib import Path

import acceptance_shards
import pytest


def spec(name: str) -> str:
    """The extracted feature file of a capability, as the runner names it."""
    return f".extracted/specs/{name}/spec.feature"


def test_a_feature_belongs_to_the_folder_that_holds_it():
    assert acceptance_shards.capability_of(spec("deliveries")) == "deliveries"
    assert acceptance_shards.capability_of(".extracted\\changes\\x\\specs\\deliveries\\spec.feature") == "deliveries"


@pytest.mark.parametrize(("text", "shard"), [("1/4", (1, 4)), ("4/4", (4, 4)), ("1/1", (1, 1))])
def test_a_shard_is_read_as_i_of_n(text: str, shard: tuple[int, int]):
    assert acceptance_shards.parse_shard(text) == shard


@pytest.mark.parametrize("text", ["0/4", "5/4", "2", "a/b", "1/4x"])
def test_a_shard_outside_1_to_n_is_refused(text: str):
    with pytest.raises(ValueError, match="1 <= i <= n"):
        acceptance_shards.parse_shard(text)


def test_features_are_balanced_by_their_seconds_not_their_count():
    seconds = {"long": 100, "a": 40, "b": 30, "c": 30}
    shards = acceptance_shards.assign([spec(n) for n in ("a", "b", "c", "long")], seconds, 2, {})
    assert shards == [[spec("long")], [spec("a"), spec("b"), spec("c")]]


def test_a_feature_with_no_recorded_time_goes_to_the_lightest_shard():
    shards = acceptance_shards.assign([spec("old"), spec("new")], {"old": 600}, 2, {})
    assert shards == [[spec("old")], [spec("new")]]


def test_several_new_features_do_not_all_land_on_one_shard():
    shards = acceptance_shards.assign([spec("x"), spec("y")], {}, 2, {})
    assert sorted(len(shard) for shard in shards) == [1, 1]


def test_a_change_s_delta_runs_on_the_shard_of_its_capability():
    delta = ".extracted/changes/c/specs/a/spec.feature"
    shards = acceptance_shards.assign([delta, spec("b"), spec("a")], {"a": 10, "b": 20}, 2, {})
    assert shards == [[spec("b")], [delta, spec("a")]]


def test_every_feature_runs_on_exactly_one_shard():
    names = [f"f{i}" for i in range(10)]
    shards = acceptance_shards.assign([spec(n) for n in names], {n: i for i, n in enumerate(names)}, 4, {})
    assert sorted(loc for shard in shards for loc in shard) == sorted(spec(n) for n in names)


def scenarios(name: str, count: int) -> list[str]:
    """The places of a feature's scenarios, as behave takes them: its file with a line number."""
    return [f"{spec(name)}:{10 * (i + 1)}" for i in range(count)]


def test_a_feature_longer_than_a_fair_share_is_split_by_scenario_among_shards():
    seconds = {"long": 120, "a": 40, "b": 40}  # a fair share of two shards is 100
    s1, s2, s3, s4 = places = scenarios("long", 4)
    shards = acceptance_shards.assign([spec("a"), spec("long"), spec("b")], seconds, 2, {spec("long"): places})
    assert shards == [[spec("a"), s1, s3], [s2, s4, spec("b")]]


def test_a_feature_no_longer_than_a_fair_share_stays_whole():
    shards = acceptance_shards.assign([spec("a"), spec("b")], {"a": 50, "b": 50}, 2, {spec("a"): scenarios("a", 4)})
    assert shards == [[spec("a")], [spec("b")]]


def test_a_feature_is_split_into_no_more_parts_than_it_has_scenarios():
    places = scenarios("long", 2)
    shards = acceptance_shards.assign([spec("long")], {"long": 100}, 4, {spec("long"): places})
    assert shards == [[places[0]], [places[1]], [], []]


def test_parts_of_a_feature_that_meet_on_one_shard_keep_the_scenarios_order():
    places = scenarios("long", 4)  # split in two parts of 60, which both go to the shard "a" is not on
    shards = acceptance_shards.assign([spec("long"), spec("a")], {"long": 120, "a": 80}, 2, {spec("long"): places})
    assert shards == [[spec("a")], places]


def test_a_split_capability_shares_out_its_delta_s_scenarios_too():
    delta = ".extracted/changes/c/specs/long/spec.feature"
    places = {delta: [f"{delta}:5"], spec("long"): scenarios("long", 3)}
    shards = acceptance_shards.assign([delta, spec("long")], {"long": 100}, 2, places)
    assert shards == [[f"{delta}:5", places[spec("long")][1]], [places[spec("long")][0], places[spec("long")][2]]]


def test_the_scenarios_of_a_feature_are_found_by_their_lines():
    text = "Feature: A\n  Rule: R\n    Scenario: one\nGiven Scenario: x\n    Scenario Outline: two\nExamples:\n"
    assert acceptance_shards.scenario_places("a/spec.feature", text) == ["a/spec.feature:3", "a/spec.feature:5"]


LOG_LINES = [
    "Acceptance (shard 1/2)\tRun\t2026-12-21T01:53:00.1234567Z .extracted/specs/a/spec.feature  Feature: A # x:1",
    "Acceptance (shard 2/2)\tRun\t2026-12-21T01:53:05.0000000Z .extracted/changes/c/specs/b/spec.feature  Feature: B",
    "Acceptance (shard 1/2)\tRun\t2026-12-21T01:53:10.0000000Z   Scenario: something",
    "Acceptance (shard 1/2)\tRun\t2026-12-21T01:54:00.0000000Z .extracted/specs/c/spec.feature  Feature: C # x:1",
    "Acceptance (shard 2/2)\tRun\t2026-12-21T01:53:35.0000000Z 1 feature passed, 0 failed, 0 skipped",
    "Acceptance (shard 1/2)\tRun\t2026-12-21T01:54:20.0000000Z 2 features passed, 0 failed, 0 skipped",
    "a line that is not from a job",
]
LOG = "\n".join(LOG_LINES)


def test_each_feature_is_timed_from_its_start_to_the_next_start_or_the_end_of_its_job():
    assert acceptance_shards.seconds_from_log(LOG) == {"a": 60, "b": 30, "c": 20}


def test_the_command_writes_the_seconds_file_in_utf8(tmp_path: Path):
    log = tmp_path / "run.log"
    log.write_text(LOG, encoding="utf-8")
    out = tmp_path / "feature-seconds.json"
    assert acceptance_shards.main([str(log)], out) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"a": 60, "b": 30, "c": 20}


def test_the_command_without_a_log_says_what_to_name(capsys: pytest.CaptureFixture[str]):
    assert acceptance_shards.main([]) == 2
    assert "gh run view" in capsys.readouterr().err


def test_the_checked_in_seconds_file_names_capabilities():
    seconds = json.loads(Path(__file__).parent.parent.joinpath("acceptance-tests/feature-seconds.json").read_text())
    assert seconds and all(isinstance(value, int) for value in seconds.values())
