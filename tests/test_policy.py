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


def test_policy_preserves_spaces_in_untracked_paths(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    (repo / "review notes.txt").write_text("evidence\n", encoding="utf-8")

    decision = inspect_changes(repo, DEFAULT_CONFIG["policy"])

    assert decision.changed_files == ["review notes.txt"]
    assert decision.changed_lines == 1


def test_policy_checks_both_sides_of_a_rename(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    (repo / "CONSTITUTION.md").write_text("protected\n", encoding="utf-8")
    git(repo, "add", "CONSTITUTION.md")
    git(repo, "commit", "-m", "add protected file")
    git(repo, "mv", "CONSTITUTION.md", "renamed.md")

    decision = inspect_changes(repo, DEFAULT_CONFIG["policy"])

    assert decision.risk == RiskLevel.HIGH
    assert decision.changed_files == ["CONSTITUTION.md", "renamed.md"]
    assert decision.forbidden_matches == ["CONSTITUTION.md"]


def test_policy_routes_changes_outside_configured_allowed_paths_high(
    tmp_path: Path,
) -> None:
    repo = repository(tmp_path)
    policy = {**DEFAULT_CONFIG["policy"], "allowed_paths": ["src/**"]}
    (repo / "notes.md").write_text("outside\n", encoding="utf-8")

    decision = inspect_changes(repo, policy)

    assert decision.risk == RiskLevel.HIGH
    assert decision.outside_allowed_paths == ["notes.md"]
    assert "changed path is outside the allowed boundary" in decision.reasons
    assert route_for_risk(decision.risk, policy) == "human"


def test_policy_accepts_change_inside_both_policy_and_agent_boundaries(
    tmp_path: Path,
) -> None:
    repo = repository(tmp_path)
    policy = {**DEFAULT_CONFIG["policy"], "allowed_paths": ["src/**"]}
    source = repo / "src" / "parser"
    source.mkdir(parents=True)
    (source / "tokens.py").write_text("TOKEN = 1\n", encoding="utf-8")

    decision = inspect_changes(
        repo,
        policy,
        agent_allowed_paths=["src/parser/**"],
    )

    assert decision.risk == RiskLevel.LOW
    assert decision.outside_allowed_paths == []


def test_policy_routes_change_outside_agent_boundary_high(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    decision = inspect_changes(
        repo,
        DEFAULT_CONFIG["policy"],
        agent_allowed_paths=["tests/**"],
    )

    assert decision.risk == RiskLevel.HIGH
    assert decision.outside_allowed_paths == ["app.py"]


def test_policy_checks_rename_source_against_allowed_paths(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    git(repo, "mv", "app.py", "src.py")
    policy = {**DEFAULT_CONFIG["policy"], "allowed_paths": ["src.py"]}

    decision = inspect_changes(repo, policy)

    assert decision.risk == RiskLevel.HIGH
    assert decision.outside_allowed_paths == ["app.py"]
