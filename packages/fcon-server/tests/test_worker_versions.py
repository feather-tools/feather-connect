"""A worker hosting installed versions from the registry, and starting a switch's target (package-switch, decisions 2 and 3).

`RegistryHosting.refresh` hosts the versions the registry says (the switched-on ones, and any
unfinished work still uses), a folder of the same name and number winning; it starts a switch's
target (its environment, its load check, a host in a free or freed slot) and takes it live, or
counts the failed start and waits longer before its next try. The registry is a fake here; the
query and the writes behind it are `test_worker_versions_registry.py`'s.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from fcon_server.hosting.users import NoFreeUserError
from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.store.errors import StoreError
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.load_check import Crashed
from fcon_server.worker.pool import HostPool
from fcon_server.worker.versions import HostableVersion, RegistryHosting, VersionSource, wait_after

TENANT = "tenant-a"
CODE = '"""The shop\'s flows."""\n'


@dataclass
class Registry:
    """A fake registry: the versions it gives, and what the worker told it."""

    versions: list[HostableVersion]
    taken: list[str] = field(default_factory=list[str])
    failed: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    refusal: InstallRefusedError | None = None
    folder: Path = Path()

    def source(self) -> VersionSource:
        return VersionSource(
            versions=lambda: self.versions,
            site_of=self.site_of,
            take_live=lambda version: self.taken.append(version.version) is None,
            count_failed=lambda version, error: self.failed.append((version.version, error)) or len(self.failed),
        )

    def site_of(self, version: HostableVersion) -> Path:
        if self.refusal is not None:
            raise self.refusal
        return self.folder


def a_version(version: str, *, is_target: bool = False) -> HostableVersion:
    return HostableVersion(uuid4(), uuid4(), "shop-flows", version, "0" * 64, 1, is_target)


@pytest.fixture
def registry(tmp_path: Path) -> Registry:
    (tmp_path / "shop_flows").mkdir()
    (tmp_path / "shop_flows" / "__init__.py").write_text(CODE, encoding="utf-8")
    return Registry([], folder=tmp_path)


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def hosting(
    registry: Registry,
    pool: HostPool,
    *,
    loaded: bytes | Crashed = b"",
    folders: Sequence[HostedCode] = (),
    clock: Clock | None = None,
) -> RegistryHosting:
    return RegistryHosting(
        registry.source(),
        TENANT,
        pool,
        {each.hosted: each for each in folders},
        load=lambda _site, _module, _package, _version: loaded,
        clock=clock or Clock(),
    )


def test_a_switched_on_version_is_hosted_from_its_environment(registry: Registry):
    registry.versions = [a_version("1.2")]
    pool = HostPool({}, size=2)

    hosting(registry, pool).refresh()

    assert dict(pool.code_of) == {
        Hosted("shop-flows", "1.2"): HostedCode(Hosted("shop-flows", "1.2"), registry.folder, "shop_flows", 1)
    }
    pool.stop_all()


def test_a_folder_of_the_same_name_and_number_wins(registry: Registry, tmp_path: Path):
    registry.versions = [a_version("1.2")]
    folder = HostedCode(Hosted("shop-flows", "1.2"), tmp_path / "src", "shop_flows")
    pool = HostPool({}, size=2)

    hosting(registry, pool, folders=[folder]).refresh()

    assert pool.code_of[Hosted("shop-flows", "1.2")] is folder
    pool.stop_all()


def test_a_target_given_as_a_folder_is_started_from_it_and_taken_live(registry: Registry, tmp_path: Path):
    """The only worker was started with --package for the version switched to: it takes the switch live."""
    registry.versions = [a_version("1.2"), a_version("1.3", is_target=True)]
    folder = HostedCode(Hosted("shop-flows", "1.3"), registry.folder, "shop_flows")
    pool = HostPool({}, size=2)

    hosting(registry, pool, folders=[folder], loaded=Crashed("never loaded: the folder was checked at start")).refresh()

    assert (registry.taken, registry.failed) == (["1.3"], [])
    assert pool.code_of[Hosted("shop-flows", "1.3")] is folder
    assert pool.take(TENANT, Hosted("shop-flows", "1.3")).process.is_running()  # the host started ahead
    pool.stop_all()


def test_a_target_given_as_a_folder_whose_host_fails_to_start_is_counted(
    registry: Registry, monkeypatch: pytest.MonkeyPatch
):
    registry.versions = [a_version("1.3", is_target=True)]
    folder = HostedCode(Hosted("shop-flows", "1.3"), registry.folder, "shop_flows")
    pool = HostPool({}, size=1)

    def no_process(_tenant_id: str, _code: HostedCode) -> None:
        raise OSError("no process can start")

    monkeypatch.setattr(pool, "start_idle", no_process)

    hosting(registry, pool, folders=[folder]).refresh()

    assert (registry.taken, registry.failed) == ([], [("1.3", "no process can start")])


def test_a_version_no_longer_needed_is_no_longer_hosted(registry: Registry):
    registry.versions = [a_version("1.2")]
    pool = HostPool({}, size=2)
    worker = hosting(registry, pool)
    worker.refresh()

    registry.versions = []
    worker.refresh()

    assert dict(pool.code_of) == {}


def test_a_version_whose_environment_fails_is_not_hosted(registry: Registry, caplog: pytest.LogCaptureFixture):
    registry.versions = [a_version("1.2")]
    registry.refusal = InstallRefusedError("environment", "a wheel does not match its SHA-256", "Publish it again.")
    pool = HostPool({}, size=2)

    hosting(registry, pool).refresh()

    assert dict(pool.code_of) == {}
    assert "can't host shop-flows 1.2: a wheel does not match its SHA-256" in caplog.text


def test_a_target_started_is_hosted_and_taken_live(registry: Registry):
    registry.versions = [a_version("1.2"), a_version("1.3", is_target=True)]
    pool = HostPool({}, size=2)

    hosting(registry, pool).refresh()

    assert registry.taken == ["1.3"]
    assert Hosted("shop-flows", "1.3") in pool.code_of
    assert pool.take(TENANT, Hosted("shop-flows", "1.3")).process.is_running()  # the host started ahead
    pool.stop_all()


def test_a_target_this_worker_started_is_not_started_twice(registry: Registry):
    registry.versions = [a_version("1.3", is_target=True)]
    pool = HostPool({}, size=1)
    worker = hosting(registry, pool)
    worker.refresh()

    worker.refresh()  # another worker's count changed the row meanwhile: it is taken live again, not started again

    assert registry.taken == ["1.3", "1.3"]
    pool.stop_all()


def test_a_target_hosted_only_for_unfinished_work_is_started_before_it_is_taken_live(registry: Registry):
    """Going back to a version this worker holds for unfinished work: its code is loaded and a host started first."""
    old = a_version("1.2")
    registry.versions = [a_version("1.3"), old]  # 1.3 switched on; 1.2 hosted for unfinished work only
    pool = HostPool({}, size=2)
    worker = hosting(registry, pool, loaded=Crashed("killed by a signal"))
    worker.refresh()

    registry.versions = [a_version("1.3"), replace(old, is_target=True)]
    worker.refresh()

    assert (registry.taken, [version for version, _ in registry.failed]) == ([], ["1.2"])
    pool.stop_all()


def test_a_target_hosted_for_unfinished_work_stays_hosted_while_its_start_waits(registry: Registry):
    """Going back to a version whose start fails: its unfinished work still runs while the switch waits to try again."""
    old = a_version("1.2")
    registry.versions = [a_version("1.3"), old]
    pool = HostPool({}, size=2)
    worker = hosting(registry, pool, loaded=Crashed("killed by a signal"))
    worker.refresh()

    registry.versions = [a_version("1.3"), replace(old, is_target=True)]
    worker.refresh()

    assert Hosted("shop-flows", "1.2") in pool.code_of
    pool.stop_all()


def test_a_target_whose_code_crashes_is_a_failed_start(registry: Registry):
    registry.versions = [a_version("1.3", is_target=True)]
    pool = HostPool({}, size=1)

    hosting(registry, pool, loaded=Crashed("killed by a signal")).refresh()

    assert registry.failed == [("1.3", "its code crashed when it was imported: killed by a signal")]
    assert registry.taken == []
    assert dict(pool.code_of) == {}


def test_a_target_with_no_free_host_slot_is_a_failed_start(registry: Registry):
    live = a_version("1.2")
    registry.versions = [live]
    pool = HostPool({}, size=1)
    worker = hosting(registry, pool)
    worker.refresh()
    busy = pool.take(TENANT, Hosted("shop-flows", "1.2"))
    registry.versions = [live, a_version("1.3", is_target=True)]

    worker.refresh()

    assert registry.failed == [("1.3", "no free host slot")]
    pool.give_back(TENANT, Hosted("shop-flows", "1.2"), busy)
    pool.stop_all()


def test_a_target_with_no_free_pool_user_is_a_failed_start_and_the_refresh_goes_on(registry: Registry):
    registry.versions = [a_version("1.2"), a_version("1.3", is_target=True)]
    pool = HostPool({}, size=2)

    def no_free_user(_site: Path, _module: str, _package: str, _version: str) -> bytes:
        raise NoFreeUserError  # every pool user taken by a running host

    RegistryHosting(registry.source(), TENANT, pool, {}, load=no_free_user, clock=Clock()).refresh()

    assert registry.failed == [("1.3", "every host user is taken")]
    assert set(pool.code_of) == {Hosted("shop-flows", "1.2")}
    pool.stop_all()


def test_a_failed_target_is_tried_again_only_after_its_wait(registry: Registry):
    target = a_version("1.3", is_target=True)
    registry.versions = [target]
    registry.refusal = InstallRefusedError("environment", "a wheel is missing", "Publish it again.")
    clock = Clock()
    worker = hosting(registry, HostPool({}, size=1), clock=clock)
    worker.refresh()

    worker.refresh()
    clock.now += wait_after(1)
    worker.refresh()

    assert registry.failed == [("1.3", "a wheel is missing"), ("1.3", "a wheel is missing")]


def test_a_switch_restarted_after_it_failed_is_tried_at_once_not_after_the_old_wait(registry: Registry):
    target = a_version("1.3", is_target=True)
    registry.versions = [target]
    registry.refusal = InstallRefusedError("environment", "a wheel is missing", "Publish it again.")
    worker = hosting(registry, HostPool({}, size=1), clock=Clock())
    worker.refresh()

    registry.versions = [replace(target, is_target=False)]  # the switch failed: no longer a target
    worker.refresh()
    registry.versions = [target]  # `fcon switch --restart`
    worker.refresh()

    assert registry.failed == [("1.3", "a wheel is missing"), ("1.3", "a wheel is missing")]


def test_each_failed_start_waits_longer_up_to_ten_minutes():
    assert [wait_after(each) for each in range(1, 7)] == [60.0, 120.0, 240.0, 480.0, 600.0, 600.0]


def test_a_store_error_leaves_the_versions_hosted_as_they_were(registry: Registry, caplog: pytest.LogCaptureFixture):
    registry.versions = [a_version("1.2")]
    pool = HostPool({}, size=2)
    worker = hosting(registry, pool)
    worker.refresh()

    def down() -> list[HostableVersion]:
        raise StoreError("the database went away")

    replace_source = replace(registry.source(), versions=down)
    RegistryHosting(replace_source, TENANT, pool, {}, load=lambda _s, _m, _p, _v: b"", clock=Clock()).refresh()

    assert Hosted("shop-flows", "1.2") in pool.code_of
    assert "the versions to host were not read" in caplog.text
    pool.stop_all()


def test_a_versions_hosted_names_its_package_and_number():
    version = HostableVersion(UUID(int=1), UUID(int=2), "shop-flows", "1.3", "0" * 64, 1, False)

    assert version.hosted == Hosted("shop-flows", "1.3")
    assert version.module == "shop_flows"


def test_a_switch_that_cant_be_taken_live_is_a_failed_start(registry: Registry):
    registry.versions = [a_version("1.3", is_target=True)]
    pool = HostPool({}, size=1)

    def refused(_version: HostableVersion) -> bool:
        raise StoreError("a name the catalog holds already")

    source = replace(registry.source(), take_live=refused)
    RegistryHosting(source, TENANT, pool, {}, load=lambda _s, _m, _p, _v: b"", clock=Clock()).refresh()

    assert registry.failed == [("1.3", "the switch could not be taken live: a name the catalog holds already")]
    assert dict(pool.code_of) == {}
    pool.stop_all()


def test_a_failed_start_that_cant_be_counted_is_logged_and_the_rest_hosted(
    registry: Registry, caplog: pytest.LogCaptureFixture
):
    registry.versions = [a_version("1.2"), a_version("1.3", is_target=True)]
    registry.refusal = None
    pool = HostPool({}, size=1)

    def down(_version: HostableVersion, _error: str) -> int | None:
        raise StoreError("the database went away")

    source = replace(registry.source(), count_failed=down)
    RegistryHosting(source, TENANT, pool, {}, load=lambda _s, _m, _p, _v: Crashed("killed"), clock=Clock()).refresh()

    assert Hosted("shop-flows", "1.2") in pool.code_of
    assert "can't host shop-flows 1.3 now: the database went away" in caplog.text
    pool.stop_all()


def test_a_target_started_here_that_cant_be_taken_live_now_is_not_hosted(
    registry: Registry, caplog: pytest.LogCaptureFixture
):
    registry.versions = [a_version("1.3", is_target=True)]
    pool = HostPool({}, size=1)
    worker = RegistryHosting(registry.source(), TENANT, pool, {}, load=lambda _s, _m, _p, _v: b"", clock=Clock())
    worker.refresh()

    def refused(_version: HostableVersion) -> bool:
        raise StoreError("the database went away")

    worker._source = replace(registry.source(), take_live=refused)  # pyright: ignore[reportPrivateUsage]
    worker.refresh()

    assert "can't host shop-flows 1.3 now: the database went away" in caplog.text
    assert dict(pool.code_of) == {}
    pool.stop_all()
