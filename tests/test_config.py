"""The default settings ship inside the package.

An installed wheel has no repository layout around it: ``nuthatch run`` must find its defaults from
any working folder, and an explicit ``load_config(path)`` must keep working.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import nuthatch
from nuthatch.config import ConfigError, defaults_file, load_config


def test_the_default_defaults_file_lives_inside_the_package() -> None:
    package_dir = Path(nuthatch.__file__).resolve().parent
    path = defaults_file().resolve()
    assert path.parent == package_dir
    assert path.name == "defaults.toml"


def test_the_defaults_load_from_a_working_folder_outside_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    config = load_config()
    assert config.model.default
    assert config.http.size_cap("default") > 0
    assert config.rate_limit("api.github.com").requests > 0


def test_the_default_model_is_the_dated_id_and_has_a_price() -> None:
    model = load_config().model
    # Without a date the id is the build of 10 September 2026, not an alias for the newest one.
    assert model.default == "deepseek/deepseek-v4.1-flash-1214"
    assert model.default in model.prices  # without a price every live run is refused


def test_an_explicit_path_still_loads_the_file_it_names(tmp_path: Path) -> None:
    copy = tmp_path / "custom.toml"
    shutil.copyfile(defaults_file(), copy)
    assert load_config(copy) == load_config()


def test_an_explicit_path_that_is_missing_is_named_in_the_error(tmp_path: Path) -> None:
    missing = tmp_path / "absent.toml"
    with pytest.raises(ConfigError) as raised:
        load_config(missing)
    assert str(missing) in str(raised.value)
