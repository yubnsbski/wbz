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
    assert config["collaboration"]["auto_invite_enabled"] is False
    assert config["collaboration"]["permission"] == "pull"


def test_idle_self_improvement_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\nruntime:\n  idle_self_improvement: true\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="idle self-improvement"):
        load_config(config_path)


def test_auto_invite_rejects_write_permission(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\ncollaboration:\n  permission: push\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="pull permission"):
        load_config(config_path)


def test_auto_invite_requires_repository_allowlist(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\ncollaboration:\n  auto_invite_enabled: true\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="allowlisted repository"):
        load_config(config_path)
