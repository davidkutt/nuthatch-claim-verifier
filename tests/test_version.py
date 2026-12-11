"""The version a run reports (V1.1 brief: version 0.2.0)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from golden import find_run

from nuthatch import __version__, cli

ROOT = Path(__file__).resolve().parents[1]


def test_the_package_reports_version_0_2_0() -> None:
    assert __version__ == "0.2.0"


def test_pyproject_declares_the_same_version() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__


def test_version_flag_prints_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"nuthatch {__version__}"


def test_the_run_record_names_the_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    out = tmp_path / "run"
    assert (
        cli.main(
            [
                "run",
                "--notes",
                "fixtures/notes",
                "--model",
                "fake:fixtures",
                "--sources",
                "fixtures/http",
                "--out",
                str(out),
            ]
        )
        == cli.EXIT_OK
    )
    data = json.loads((find_run(out) / "report.json").read_text(encoding="utf-8"))
    assert data["run"]["tool"] == f"nuthatch {__version__}"
