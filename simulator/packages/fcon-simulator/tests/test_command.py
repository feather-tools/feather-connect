"""Tests of the fcon-simulator command (fcon_simulator.command, settings, plugins; tasks 1.1, 3.5).

Its settings, the production refusal, plug-ins found by entry point and picked by
FCON_SIMULATOR_SYSTEMS, and the command itself, run as a person runs it.
"""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shop_system import START

from fcon_simulator.command import run
from fcon_simulator.plugins import installed_systems, pick_systems
from fcon_simulator.settings import Settings, SettingsError, read_settings
from fcon_simulator.state import Kept
from fcon_simulator.store import Store

COMMAND = Path(sys.executable).parent / "fcon-simulator"
PRODUCTION_REFUSAL = (
    "error: The simulator never runs in production (FCON_ENVIRONMENT is production).\n"
    "  Run it only in development and test environments: unset FCON_ENVIRONMENT or set it to development or test.\n"
)
WAIT_S = 20.0
LOCAL = "http://127.0.0.1"  # an address the app answers at


def stop(process: subprocess.Popen[str]) -> None:
    """Ask the command to stop as a host or a person at a terminal does (packages/fcon-cli/tests/test_server_command.py)."""
    if sys.platform == "win32":
        process.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        process.send_signal(signal.SIGTERM)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def in_an_empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test runs from an empty folder, where the command's default state file is made."""
    monkeypatch.chdir(tmp_path)


# -- settings --------------------------------------------------------------------


def test_the_settings_default_to_this_machine_every_system_and_seed_131():
    assert read_settings({}) == Settings(
        host="127.0.0.1", port=8131, systems=None, seed=131, database="fcon-simulator.sqlite3"
    )


def test_each_setting_is_read_from_its_variable():
    settings = read_settings(
        {
            "FCON_SIMULATOR_HOST": "192.0.2.10",
            "FCON_SIMULATOR_PORT": "9131",
            "FCON_SIMULATOR_SYSTEMS": " erp-1 , other ,",
            "FCON_SIMULATOR_SEED": "7",
            "FCON_SIMULATOR_ALLOWED_HOSTS": " simulator , Sim.Example ,",
            "FCON_SIMULATOR_DATABASE": " /var/lib/simulator/state.sqlite3 ",
        }
    )

    assert settings == Settings(
        host="192.0.2.10",
        port=9131,
        systems=("erp-1", "other"),
        seed=7,
        allowed_hosts=("simulator", "sim.example"),
        database="/var/lib/simulator/state.sqlite3",
    )


@pytest.mark.parametrize(
    ("environ", "what"),
    [
        ({"FCON_SIMULATOR_PORT": "web"}, "FCON_SIMULATOR_PORT is 'web', not a port number."),
        ({"FCON_SIMULATOR_PORT": "70000"}, "FCON_SIMULATOR_PORT is '70000', not a port number."),
        ({"FCON_SIMULATOR_SEED": "seven"}, "FCON_SIMULATOR_SEED is 'seven', not a whole number."),
        ({"FCON_SIMULATOR_PORT": "\u00b2"}, "FCON_SIMULATOR_PORT is '\u00b2', not a port number."),
        ({"FCON_SIMULATOR_SEED": "\u00b2"}, "FCON_SIMULATOR_SEED is '\u00b2', not a whole number."),
        ({"FCON_SIMULATOR_SEED": "-7"}, "FCON_SIMULATOR_SEED is '-7', not a whole number."),
    ],
    ids=[
        "port-word",
        "port-too-high",
        "seed-word",
        "port-superscript-digit",
        "seed-superscript-digit",
        "seed-negative",
    ],
)
def test_a_setting_that_cannot_be_used_says_what_is_wrong(environ: dict[str, str], what: str):
    with pytest.raises(SettingsError) as refused:
        read_settings(environ)

    assert refused.value.text().splitlines()[0] == f"error: {what}"


@pytest.mark.parametrize("value", ["production", " Production ", "PRODUCTION"])
def test_the_simulator_refuses_production_settings(value: str):
    with pytest.raises(SettingsError) as refused:
        read_settings({"FCON_ENVIRONMENT": value})

    assert refused.value.text() + "\n" == PRODUCTION_REFUSAL


@pytest.mark.parametrize("value", ["development", "test", ""])
def test_the_simulator_runs_in_development_and_test_settings(value: str):
    assert read_settings({"FCON_ENVIRONMENT": value}).port == 8131


# -- plug-ins ----------------------------------------------------------------------


def test_the_installed_systems_are_found_by_their_entry_points():
    assert (installed_systems()["erp-1"].title, installed_systems()["pos-1"].title) == ("ERP 1", "POS 1")


def test_every_installed_system_runs_unless_the_setting_names_some():
    installed = installed_systems()

    assert pick_systems(installed, None) == list(installed.values())


def test_the_systems_named_run_in_the_order_named():
    installed = installed_systems()

    assert [system.name for system in pick_systems(installed, ("pos-1", "erp-1"))] == ["pos-1", "erp-1"]


def test_a_system_name_not_installed_is_refused_naming_the_installed_ones():
    installed = {"erp-1": installed_systems()["erp-1"]}  # whatever other plug-ins the workspace holds

    with pytest.raises(SettingsError) as refused:
        pick_systems(installed, ("erp", "erp-1"))

    assert refused.value.text() == (
        "error: FCON_SIMULATOR_SYSTEMS names erp, which is not installed.\n"
        "  Name some of the installed systems (erp-1), or unset it to run them all."
    )


# -- the command ---------------------------------------------------------------------


def test_the_command_serves_the_app_with_the_settings():
    served: list[tuple[FastAPI, Settings]] = []

    code = run({"FCON_SIMULATOR_PORT": "9131"}, lambda app, settings: served.append((app, settings)))

    assert code == 0
    assert served[0][1].port == 9131


@pytest.mark.parametrize("host", ["192.0.2.10", "simulator"])
def test_the_command_serves_at_its_host_and_the_allowed_host_names(host: str):
    answered: list[int] = []
    environ = {"FCON_SIMULATOR_HOST": "192.0.2.10", "FCON_SIMULATOR_ALLOWED_HOSTS": "simulator"}

    def serve_app(app: FastAPI, settings: Settings) -> None:
        with TestClient(app) as client:
            answered.append(client.get("/readyz", headers={"Host": f"{host}:8131"}).status_code)

    run(environ, serve_app)

    assert answered == [200]


def test_the_command_refuses_production_and_starts_nothing(capsys: pytest.CaptureFixture[str]):
    served: list[Settings] = []

    code = run({"FCON_ENVIRONMENT": "production"}, lambda app, settings: served.append(settings))

    assert (code, served) == (2, [])
    assert capsys.readouterr().err == PRODUCTION_REFUSAL


def test_the_command_keeps_its_state_in_the_file_the_setting_names(tmp_path: Path):
    path = tmp_path / "state" / "simulator.sqlite3"
    path.parent.mkdir()
    environ = {"FCON_SIMULATOR_SYSTEMS": "erp-1", "FCON_SIMULATOR_DATABASE": str(path)}
    materials: list[str] = []

    def delete_the_espresso_machine(app: FastAPI, settings: Settings) -> None:
        with TestClient(app, base_url=LOCAL) as client:
            client.delete("/api/systems/erp-1/entries/materials/FG-1001")

    def read_materials(app: FastAPI, settings: Settings) -> None:
        with TestClient(app, base_url=LOCAL) as client:
            served = client.get("/api/systems/erp-1").json()["serves"]["materials"]
            materials.extend(material["material"] for material in served)

    run(environ, delete_the_espresso_machine)
    run(environ, read_materials)  # the file is free again once the first run has stopped

    assert materials[:2] == ["FG-1002", "FG-1003"]
    assert "FG-1001" not in materials


def test_the_command_refuses_a_state_file_holding_an_entry_a_system_no_longer_takes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    path = str(tmp_path / "simulator.sqlite3")
    environ = {"FCON_SIMULATOR_SYSTEMS": "pos-1", "FCON_SIMULATOR_DATABASE": path}
    run(environ, lambda app, settings: None)
    store = Store(path)
    with store.changes():
        store.put_entry("pos-1", "bill-lines", "B-0001-1", Kept({"line_id": "B-0001-1", "quantity": "many"}, START, 1))
    store.close()

    code = run(environ, lambda app, settings: None)

    assert code == 2
    assert capsys.readouterr().err.startswith(
        "error: The state file holds an entry of POS 1's bill-lines that it no longer takes:"
    )
    Store(path).close()  # closed again after the refusal


def test_the_command_refuses_a_state_file_another_simulator_has_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    path = str(tmp_path / "simulator.sqlite3")
    other = Store(path)
    try:
        code = run({"FCON_SIMULATOR_DATABASE": path}, lambda app, settings: None)
    finally:
        other.close()

    assert code == 2
    assert capsys.readouterr().err == (
        f"error: The state file {path} is in use by another simulator.\n"
        "  Stop the other simulator, or give this one a file of its own in FCON_SIMULATOR_DATABASE.\n"
    )


def test_the_command_refuses_a_system_not_installed(capsys: pytest.CaptureFixture[str]):
    code = run({"FCON_SIMULATOR_SYSTEMS": "erp"}, lambda app, settings: None)

    assert code == 2
    assert "FCON_SIMULATOR_SYSTEMS names erp" in capsys.readouterr().err


def test_the_command_run_by_a_person_answers_until_stopped(tmp_path: Path):
    port = free_port()
    env = {
        **os.environ,
        "FCON_ENVIRONMENT": "test",
        "FCON_SIMULATOR_PORT": str(port),
        "FCON_SIMULATOR_SYSTEMS": "erp-1",
    }
    process = subprocess.Popen(
        [COMMAND],
        cwd=tmp_path,
        env=env,
        stderr=subprocess.PIPE,
        text=True,
        # Its own process group, so the stop signal reaches it alone.
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        start_new_session=sys.platform != "win32",
    )
    try:
        deadline = time.monotonic() + WAIT_S
        while True:
            try:
                ready = httpx.get(f"http://127.0.0.1:{port}/readyz")
                break
            except httpx.TransportError:
                assert time.monotonic() < deadline, "the simulator did not start"
                time.sleep(0.1)
        signed_in = httpx.post(
            f"http://127.0.0.1:{port}/systems/erp-1/oauth/token",
            data={"grant_type": "client_credentials"},
            auth=("fcon-test", "any-secret"),
        )
    finally:
        stop(process)
        _out, err = process.communicate(timeout=WAIT_S)

    assert (ready.json(), signed_in.status_code, process.returncode) == ({"status": "ready"}, 200, 0)
    assert "Traceback" not in err
    assert "simulator erp-1 POST /systems/erp-1/oauth/token 200 " in err
    assert f"http://127.0.0.1:{port}/" in err
    assert (tmp_path / "fcon-simulator.sqlite3").exists()  # its state, in the folder it started in


def test_the_command_run_by_a_person_in_production_says_why_it_will_not_start(tmp_path: Path):
    env = {**os.environ, "FCON_ENVIRONMENT": "production"}

    ended = subprocess.run(
        [COMMAND], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=WAIT_S, check=False
    )

    assert (ended.returncode, ended.stderr) == (2, PRODUCTION_REFUSAL)
