"""The reserved-names check in `ci` mode, run against throwaway git repositories.

After a force push `github.event.before` names a commit the checkout no longer
has. The check then has to compare with main: a missing commit is neither a
finding nor a reason to skip the commit messages.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).parents[1] / ".github" / "scripts" / "reserved_names_guard.py"

# Assembled from parts: the check scans this file too.
RESERVED = "dr" + "aft-0" + "4"
MISSING = "c4e2118a1e43828fe7a8dfc290d86d1683125126"
NEW_REF = "0" * 40


def git(*args):
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(message):
    git("commit", "-q", "--allow-empty", "-m", message)
    return git("rev-parse", "HEAD")


def guard(commit_range):
    return subprocess.run(
        [sys.executable, str(GUARD), "ci"],
        env={**os.environ, "GUARD_RANGE": commit_range},
        capture_output=True,
        text=True,
    )


@pytest.fixture(autouse=True)
def repo(tmp_path, monkeypatch):
    """A repository whose origin/main holds one commit, with a branch checked out."""
    for var in [v for v in os.environ if v.startswith("GIT_")]:
        monkeypatch.delenv(var)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    commit("on main")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "topic")


@pytest.mark.parametrize("base", [MISSING, NEW_REF], ids=["force-push", "new-branch"])
class TestBaseIsNotInTheCheckout:
    def test_clean_commits_pass(self, base):
        head = commit("a clean message")
        result = guard(f"{base}..{head}")
        assert result.returncode == 0, result.stderr

    def test_every_commit_since_main_is_checked(self, base):
        bad = commit(f"mentions {RESERVED}")
        head = commit("a clean message on top")
        result = guard(f"{base}..{head}")
        assert result.returncode == 1
        assert f"message of commit {bad[:12]}" in result.stderr
        assert "Traceback" not in result.stderr

    def test_a_reserved_name_in_a_file_is_found(self, base):
        Path("note.md").write_text(f"see {RESERVED}\n", encoding="utf-8")
        git("add", "note.md")
        head = commit("a clean message")
        result = guard(f"{base}..{head}")
        assert result.returncode == 1
        assert "reserved identifier: note.md:1" in result.stderr
        assert "Traceback" not in result.stderr


def test_commits_already_on_main_are_not_reported_on_a_branch():
    commit(f"old, mentions {RESERVED}")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    head = commit("a clean message")
    result = guard(f"{MISSING}..{head}")
    assert result.returncode == 0, result.stderr


def test_a_force_push_to_main_itself_is_checked():
    # origin/main is the pushed commit then, so main..head would be empty.
    bad = commit(f"mentions {RESERVED}")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    result = guard(f"{MISSING}..{bad}")
    assert result.returncode == 1
    assert f"message of commit {bad[:12]}" in result.stderr


def test_without_main_the_check_fails():
    head = commit("a clean message")
    git("update-ref", "-d", "refs/remotes/origin/main")
    assert guard(f"{MISSING}..{head}").returncode != 0


def test_a_known_base_limits_the_check_to_the_new_commits():
    base = commit(f"already pushed, mentions {RESERVED}")
    clean = commit("a clean message")
    assert guard(f"{base}..{clean}").returncode == 0
    bad = commit(f"mentions {RESERVED}")
    result = guard(f"{clean}..{bad}")
    assert result.returncode == 1
    assert f"message of commit {bad[:12]}" in result.stderr
