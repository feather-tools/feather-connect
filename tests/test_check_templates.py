"""Tests of `scripts/check_templates.py`: each template copied into a fresh folder, then checked and tested (#125).

No test runs `fcon`: the command runner is passed in and records each command and its folder.
"""

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

import check_templates


def template(root: Path, folder: str, *names: str) -> None:
    """A template package under packages/templates/ whose pyproject.toml declares the named templates."""
    package = root / "packages" / "templates" / folder
    package.mkdir(parents=True)
    lines = "".join(f'{name} = "{folder.replace("-", "_")}:{name}"\n' for name in names)
    text = f'[project]\nname = "{folder}"\n\n[project.entry-points."fcon.templates"]\n{lines}'
    (package / "pyproject.toml").write_text(text, encoding="utf-8")


class Runner:
    """Stands in for subprocess.run: keeps each command with its folder, and fails the one ending in `fails`."""

    def __init__(self, fails: str | None = None):
        self.calls: list[tuple[list[str], Path]] = []
        self.fails = fails

    def __call__(self, command: Sequence[str], *, cwd: Path, check: bool) -> object:
        self.calls.append((list(command), cwd))
        if self.fails and command[-1] == self.fails:
            raise subprocess.CalledProcessError(1, command)
        return None


def test_the_templates_are_the_entry_point_names_of_each_template_package(tmp_path: Path):
    template(tmp_path, "fcon-template-b", "beta")
    template(tmp_path, "fcon-template-a", "alpha", "gamma")

    assert check_templates.template_names(tmp_path) == ["alpha", "beta", "gamma"]


def test_a_template_is_copied_checked_then_tested_in_its_own_new_folder(tmp_path: Path):
    runner = Runner()
    copies = tmp_path / "copies"
    copies.mkdir()

    check_templates.check_template(tmp_path, "alpha", copies, runner)

    fcon = ["uv", "run", "--project", str(tmp_path), "fcon"]
    assert runner.calls == [
        ([*fcon, "new", "--template", "alpha"], copies / "copy-alpha"),
        ([*fcon, "check"], copies / "copy-alpha"),
        ([*fcon, "test"], copies / "copy-alpha"),
    ]


def test_a_folder_already_there_is_refused_as_not_fresh(tmp_path: Path):
    (tmp_path / "copy-alpha").mkdir()

    with pytest.raises(FileExistsError):
        check_templates.check_template(tmp_path, "alpha", tmp_path, Runner())


def test_main_checks_every_template(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    template(tmp_path, "fcon-template-a", "alpha", "beta")
    runner = Runner()

    code = check_templates.main([str(tmp_path / "copies")], root=tmp_path, run=runner)

    assert code == 0
    assert [command[-1] for command, _ in runner.calls if "new" in command] == ["alpha", "beta"]
    assert "2 templates copied, checked and tested" in capsys.readouterr().out


def test_a_failed_step_is_reported_with_its_template(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    template(tmp_path, "fcon-template-a", "alpha")

    code = check_templates.main([str(tmp_path / "copies")], root=tmp_path, run=Runner(fails="check"))

    assert code == 1
    assert "template alpha: fcon check failed" in capsys.readouterr().err


def test_no_template_found_is_a_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    code = check_templates.main([str(tmp_path / "copies")], root=tmp_path, run=Runner())

    assert code == 2
    assert "no template" in capsys.readouterr().err


def test_a_copy_folder_already_there_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    template(tmp_path, "fcon-template-a", "alpha")
    (tmp_path / "copies" / "copy-alpha").mkdir(parents=True)

    code = check_templates.main([str(tmp_path / "copies")], root=tmp_path, run=Runner())

    assert code == 2
    assert "already exists" in capsys.readouterr().err
