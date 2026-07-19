import subprocess
from pathlib import Path

from wbz.config import DEFAULT_CONFIG
from wbz.models import RiskLevel
from wbz.policy import inspect_changes, route_for_risk


def git(repository: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={repository}", *args],
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "WBZ Test")
    git(repo, "config", "user.email", "test@wbz.local")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "initial")
    return repo


def test_policy_routes_normal_change_low_and_forbidden_change_high(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    policy = DEFAULT_CONFIG["policy"]
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    low = inspect_changes(repo, policy)
    assert low.risk == RiskLevel.LOW
    assert route_for_risk(low.risk, policy) == "auto"

    (repo / "CONSTITUTION.md").write_text("changed\n", encoding="utf-8")
    high = inspect_changes(repo, policy)
    assert high.risk == RiskLevel.HIGH
    assert "CONSTITUTION.md" in high.forbidden_matches
    assert route_for_risk(high.risk, policy) == "human"
