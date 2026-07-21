from pathlib import Path

import pytest

from wbz.config import load_config


def test_config_merges_safe_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text("version: 1\nruntime:\n  max_attempts: 2\n", encoding="utf-8")
    config, _ = load_config(config_path)
    assert config["runtime"]["max_attempts"] == 2
    assert config["runtime"]["max_parallel_tasks"] == 1
    assert config["runtime"]["idle_self_improvement"] is False


def test_idle_self_improvement_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\nruntime:\n  idle_self_improvement: true\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="idle self-improvement"):
        load_config(config_path)


def test_empty_check_command_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\nchecks:\n  - name: unit\n    command: []\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="non-empty command"):
        load_config(config_path)


def test_checks_must_be_a_list(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text("version: 1\nchecks: invalid\n", encoding="utf-8")

    with pytest.raises(ValueError, match="checks must be a list"):
        load_config(config_path)


def test_unknown_policy_field_is_rejected_instead_of_weakening_boundary(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\npolicy:\n  allowed_path:\n    - src/**\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"policy\.allowed_path"):
        load_config(config_path)


def test_unknown_top_level_and_check_fields_are_rejected(tmp_path: Path) -> None:
    top_level = tmp_path / "top-level.yaml"
    top_level.write_text("version: 1\nruntim: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"unknown wbz\.yaml field.*runtim"):
        load_config(top_level)

    check_field = tmp_path / "check-field.yaml"
    check_field.write_text(
        "version: 1\nchecks:\n  - name: unit\n    command: [python, -m, pytest]\n"
        "    shell: true\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"checks\[0\]\.shell"):
        load_config(check_field)


def test_nested_sections_must_remain_mappings(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text("version: 1\npolicy: disabled\n", encoding="utf-8")

    with pytest.raises(ValueError, match="policy must be a mapping"):
        load_config(config_path)
