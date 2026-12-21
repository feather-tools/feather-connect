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
    shards = acceptance_shards.assign([spec(n) for n in ("a", "b", "c", "long")], seconds, 2)
    assert shards == [[spec("long")], [spec("a"), spec("b"), spec("c")]]


def test_a_feature_with_no_recorded_time_goes_to_the_lightest_shard():
    shards = acceptance_shards.assign([spec("old"), spec("new")], {"old": 600}, 2)
    assert shards == [[spec("old")], [spec("new")]]


def test_several_new_features_do_not_all_land_on_one_shard():
    shards = acceptance_shards.assign([spec("x"), spec("y")], {}, 2)
    assert sorted(len(shard) for shard in shards) == [1, 1]


def test_a_change_s_delta_runs_on_the_shard_of_its_capability():
    delta = ".extracted/changes/c/specs/a/spec.feature"
    shards = acceptance_shards.assign([delta, spec("b"), spec("a")], {"a": 10, "b": 20}, 2)
    assert shards == [[spec("b")], [delta, spec("a")]]


def test_every_feature_runs_on_exactly_one_shard():
    names = [f"f{i}" for i in range(10)]
    shards = acceptance_shards.assign([spec(n) for n in names], {n: i for i, n in enumerate(names)}, 4)
    assert sorted(loc for shard in shards for loc in shard) == sorted(spec(n) for n in names)


REPORT = (
    '<div class="feature"></div>'
    '<div class="scenario"><span class="scenario_file">.extracted/specs/a/spec.feature:17</span>'
    '<span class="step duration">(1.500s)</span><span class="step duration">(2.000s)</span></div>'
    '<div class="scenario"><span class="scenario_file">.extracted/changes/c/specs/b/spec.feature:4</span>'
    '<span class="step duration">(0.400s)</span></div>'
)


def test_the_seconds_are_summed_per_capability_across_the_reports():
    assert acceptance_shards.seconds_from_reports([REPORT, REPORT]) == {"a": 7, "b": 1}


def test_the_command_writes_the_seconds_file_in_utf8(tmp_path: Path):
    report = tmp_path / "behave-report.html"
    report.write_text(REPORT, encoding="utf-8")
    out = tmp_path / "feature-seconds.json"
    assert acceptance_shards.main([str(report)], out) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"a": 4, "b": 0}


def test_the_command_without_reports_says_what_to_name(capsys: pytest.CaptureFixture[str]):
    assert acceptance_shards.main([]) == 2
    assert "behave HTML reports" in capsys.readouterr().err


def test_the_checked_in_seconds_file_names_capabilities():
    seconds = json.loads(Path(__file__).parent.parent.joinpath("acceptance-tests/feature-seconds.json").read_text())
    assert seconds and all(isinstance(value, int) for value in seconds.values())
