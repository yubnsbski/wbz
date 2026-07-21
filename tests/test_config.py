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
    assert config["outreach"]["enabled"] is False
    assert config["outreach"]["follow_up_delays_days"] == [7, 21]


def test_idle_self_improvement_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\nruntime:\n  idle_self_improvement: true\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="idle self-improvement"):
        load_config(config_path)


def test_unbounded_outreach_configuration_is_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "wbz.yaml"
    config_path.write_text(
        "version: 1\noutreach:\n  max_follow_ups: 3\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="one delay per follow-up"):
        load_config(config_path)
