"""The worker's cache of environments and its clean-up (package-install, design decision 8).

A folder is removed when no open install or unfinished task needs its version and the version
is installed in no tenant, or it was unused for 7 days. A temporary folder a worker left behind
goes after a day. The database's answer is a dict here: no database.
"""

import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fcon_server.worker import environment_cache
from fcon_server.worker.environment_cache import Kept, KeptOf, clean_cache, default_cache
from fcon_server.worker.environments import BUILDING, SITE, USED

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
A, B, C, D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


def cached(cache: Path, checksum: str, used_days_ago: float) -> Path:
    """An environment of the cache, last used `used_days_ago`."""
    folder = cache / checksum
    (folder / SITE).mkdir(parents=True)
    (folder / USED).touch()
    when = (NOW - timedelta(days=used_days_ago)).timestamp()
    os.utime(folder / USED, (when, when))
    return folder


def answering(kept: Mapping[str, Kept]) -> tuple[KeptOf, list[Sequence[str]]]:
    asked: list[Sequence[str]] = []

    def kept_of(checksums: Sequence[str]) -> Mapping[str, Kept]:
        asked.append(sorted(checksums))
        return {checksum: kept[checksum] for checksum in checksums if checksum in kept}

    return kept_of, asked


def test_only_folders_no_version_needs_are_removed(tmp_path: Path):
    cached(tmp_path, A, 1)  # installed, used yesterday: kept
    cached(tmp_path, B, 8)  # installed, unused for 8 days: removed
    cached(tmp_path, C, 1)  # installed nowhere: removed
    cached(tmp_path, D, 30)  # installed nowhere, but an install needs it: kept
    kept_of, asked = answering({A: Kept(True, False), B: Kept(True, False), D: Kept(False, True)})

    removed = clean_cache(tmp_path, kept_of, NOW)

    assert removed == 2
    assert sorted(path.name for path in tmp_path.iterdir()) == [A, D]
    assert asked == [[A, B, C, D]]


def test_an_environment_leaves_its_place_before_its_removal_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cached(tmp_path, C, 1)  # installed nowhere: removed
    seen: list[tuple[str, bool]] = []

    def half_removed(path: Path, *, ignore_errors: bool = False) -> None:
        seen.append((path.name, (tmp_path / C).exists()))  # and stops half way: a crash, a full disk

    monkeypatch.setattr(environment_cache.shutil, "rmtree", half_removed)
    kept_of, _ = answering({})

    assert clean_cache(tmp_path, kept_of, NOW) == 1
    assert [(name.startswith(BUILDING), there) for name, there in seen] == [(True, False)]
    assert not (tmp_path / C).exists()  # a build never finds the half-removed folder under its name
    assert [path.name for path in tmp_path.iterdir()] == [seen[0][0]]  # left building: gone after a day


def test_an_environment_another_worker_removed_first_is_not_counted(tmp_path: Path):
    assert environment_cache._remove(tmp_path / C, "its version is installed nowhere") is False  # pyright: ignore[reportPrivateUsage]


def test_a_temporary_folder_left_for_a_day_is_removed(tmp_path: Path):
    old = tmp_path / f"{BUILDING}old"
    old.mkdir()
    fresh = tmp_path / f"{BUILDING}fresh"
    fresh.mkdir()
    when = (NOW - timedelta(hours=25)).timestamp()
    os.utime(old, (when, when))
    os.utime(fresh, (NOW.timestamp(), NOW.timestamp()))
    kept_of, _ = answering({})

    assert clean_cache(tmp_path, kept_of, NOW) == 1
    assert [path.name for path in tmp_path.iterdir()] == [fresh.name]


def test_a_cache_not_made_yet_is_clean(tmp_path: Path):
    kept_of, asked = answering({})

    assert clean_cache(tmp_path / "none", kept_of, NOW) == 0
    assert asked == []


def test_what_is_not_an_environment_is_left_alone(tmp_path: Path):
    (tmp_path / "notes.txt").write_text("the operator's")
    (tmp_path / "not-a-checksum").mkdir()
    kept_of, asked = answering({})

    assert clean_cache(tmp_path, kept_of, NOW) == 0
    assert asked == []
    assert len(list(tmp_path.iterdir())) == 2


def test_the_default_cache_is_under_the_users_cache_folder(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", "/home/worker")

    assert default_cache() == Path("/home/worker/.cache/fcon/environments")
