"""`scripts/load_report.py`: a speed beside its target and the last runs, and the report a person reads (#283)."""

import json
from pathlib import Path

import pytest
from load_report import (
    KNOWN_MISSES,
    SPEEDS,
    KnownMiss,
    Line,
    Measured,
    earlier_runs,
    format_report,
    judged,
    report_json,
)


@pytest.fixture(autouse=True)
def no_known_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test names the known misses it needs, whatever the product's are."""
    for name in list(KNOWN_MISSES):
        monkeypatch.delitem(KNOWN_MISSES, name)


def _run(processor: str = "4 x fast", load: int = 1, at: str = "2027-01-03", **values: float) -> Measured:
    named = {name.replace("_", "-"): value for name, value in values.items()}
    return Measured(processor, {"size": load}, named, {}, at, "abc")


def _measured(name: str, value: float) -> Measured:
    return Measured("4 x fast", {"size": 1}, {name: value})


def _only(lines: list[Line]) -> Line:
    (line,) = lines
    return line


@pytest.mark.parametrize(
    ("name", "met", "missed"),
    [("first-load", 15_000, 14_999), ("answer", 200, 201), ("day", 5_000_000, 4_999_999)],
)
def test_a_number_worse_than_its_target_is_too_slow(name: str, met: float, missed: float):
    assert not _only(judged(_measured(name, met), [])).is_too_slow
    assert _only(judged(_measured(name, missed), [])).is_too_slow


def test_a_number_a_fifth_worse_than_the_middle_of_the_last_runs_is_too_slow():
    earlier = [_run(first_load=each, answer=100) for each in (29_000, 30_000, 31_000)]

    assert not _only(judged(_run(first_load=24_000), earlier)).is_too_slow
    line = _only(judged(_run(first_load=23_000), earlier))
    assert (line.is_too_slow, line.usual) == (True, 30_000)
    assert line.verdict == "TOO SLOW: 23% worse than usual"
    assert _only(judged(_run(answer=121), earlier)).is_too_slow
    assert not _only(judged(_run(answer=50), earlier)).is_too_slow


def test_with_two_runs_to_compare_with_only_the_target_counts():
    earlier = [_run(first_load=30_000)] * 2

    assert _only(judged(_run(first_load=16_000), earlier)).verdict == "ok"


def test_only_runs_of_the_same_load_on_the_same_processor_are_compared():
    others = [_run(first_load=30_000, processor="4 x slow")] * 3 + [_run(first_load=30_000, load=2)] * 3

    assert _only(judged(_run(first_load=16_000), others)).usual is None


def test_a_slowdown_that_is_accepted_stops_failing_after_three_runs():
    fast = [_run(first_load=30_000)] * 4
    slow = _run(first_load=18_000)

    assert _only(judged(slow, [*fast, slow, slow])).is_too_slow
    assert not _only(judged(slow, [*fast, slow, slow, slow])).is_too_slow


def test_a_known_miss_comes_first_and_does_not_fail_the_run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(KNOWN_MISSES, "arrival", KnownMiss(254))

    lines = judged(_run(first_load=20_000, arrival=40), [_run(arrival=38)] * 4)

    assert [(each.name, each.verdict) for each in lines] == [("arrival", "missed, known: #254"), ("first-load", "ok")]
    assert not any(each.is_too_slow for each in lines)


def test_a_known_miss_that_gets_much_worse_is_too_slow(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(KNOWN_MISSES, "arrival", KnownMiss(254))

    assert _only(judged(_run(arrival=60), [_run(arrival=40)] * 4)).verdict == "TOO SLOW: 50% worse than usual"


def test_a_known_miss_that_varies_from_run_to_run_is_not_compared(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(KNOWN_MISSES, "answer", KnownMiss(148, is_steady=False))

    assert _only(judged(_run(answer=2_300), [_run(answer=216)] * 4)).verdict == "missed, known: #148"


def test_a_known_miss_that_is_met_still_shows_its_mark(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(KNOWN_MISSES, "arrival", KnownMiss(254))

    assert _only(judged(_run(arrival=5), [])).verdict == "met, still marked: #254"


def test_a_number_without_a_target_is_only_reported():
    assert _only(judged(_run(plain=900), [_run(plain=1)] * 4)).verdict == "reported only"


def test_the_report_shows_each_number_with_its_target_the_usual_one_and_its_note():
    run = Measured("4 x fast", {"size": 1}, {"first-load": 12_345.6, "answer": 42.25}, {"answer": "2 not taken"}, "now")

    assert format_report(run, judged(run, []), [_run()]).splitlines() == [
        "Load run of now on 4 x fast: FAIL",
        "  earlier runs: 1, of which 1 can be compared with this one",
        "  Q-02  First load of new records, until sealed: 12,346 records a second  TOO SLOW: misses its target",
        "        target 15,000, usual -",
        "  Q-18  Webhook answered, 99 in 100 within: 42.2 ms  ok",
        "        target 200, usual -",
        "        2 not taken",
    ]
    assert format_report(_run(answer=1), judged(_run(answer=1), []), []).splitlines()[0].endswith("PASS")


def test_a_run_kept_as_json_is_read_back_the_newest_last(tmp_path: Path):
    for name, at in (("b", "2027-01-10"), ("a", "2027-01-17")):
        run = _run(at=at, first_load=20_000)
        (tmp_path / name).mkdir()
        (tmp_path / name / "report.json").write_text(report_json(run, judged(run, [])), encoding="utf-8")

    assert earlier_runs(tmp_path) == [
        _run(at="2027-01-10", first_load=20_000),
        _run(at="2027-01-17", first_load=20_000),
    ]
    kept = json.loads((tmp_path / "a" / "report.json").read_text(encoding="utf-8"))
    assert (kept["passed"], kept["verdicts"]) == (True, {"first-load": "ok"})


def test_every_target_is_the_one_of_the_requirements():
    requirements = (Path(__file__).parents[1] / "docs" / "requirements.md").read_text(encoding="utf-8")
    rows = {line.split("|")[1].strip(): line for line in requirements.splitlines() if line.startswith("| Q-")}

    assert "30 s or less for 95 in 100" in rows["Q-01"]
    assert SPEEDS["arrival"].target == 30
    assert "At least 15,000 rows a second per worker" in rows["Q-02"]
    assert SPEEDS["first-load"].target == 15_000
    assert "At least 5 million records a day" in rows["Q-03"]
    assert SPEEDS["day"].target == 5_000_000
    assert "within 200 ms for 99 in 100" in rows["Q-18"]
    assert SPEEDS["answer"].target == 200
