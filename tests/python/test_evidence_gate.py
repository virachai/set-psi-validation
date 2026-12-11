"""Tests for evidence_gate.py (RFC 022) against real throwaway git repositories."""

import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[2] / "scripts" / "python"))

from evidence_gate import (
    EXIT_FAIL,
    EXIT_GIT_ERROR,
    EXIT_OK,
    ZERO_SHA,
    is_protected,
    main,
    parse_retractions,
)

MARKET = "market-data/2026-10-05-165800-atc.json"
PREDICTION = "predictions/2026-10-05-092800-full_day.json"
VALIDATION = "validation/2026-10-05-092800-full_day.json"


def git(repo: pathlib.Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def commit_all(repo: pathlib.Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repo with one committed file in each evidence folder."""
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "gate@example.com")
    git(tmp_path, "config", "user.name", "gate-test")
    git(tmp_path, "config", "commit.gpgsign", "false")  # throwaway repo only
    git(tmp_path, "config", "core.autocrlf", "false")
    for rel in (MARKET, PREDICTION, VALIDATION, "market-data/README.md"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"value": 1}\n', encoding="utf-8")
    commit_all(tmp_path, "base")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def retract(repo: pathlib.Path, *paths: str) -> None:
    file = repo / "integrity" / "retractions.txt"
    file.parent.mkdir(exist_ok=True)
    file.write_text("# header\n\n" + "".join(f"{p}  # wrong window\n" for p in paths))


# --- worktree mode ---


class TestWorktree:
    def test_unchanged_passes(self, repo):
        assert main(["worktree"]) == EXIT_OK

    def test_new_file_passes(self, repo):
        (repo / "market-data" / "2026-10-06-165800-atc.json").write_text("{}\n")
        assert main(["worktree"]) == EXIT_OK

    def test_modified_market_file_fails_and_is_named(self, repo, capsys):
        (repo / MARKET).write_text('{"value": 2}\n')
        assert main(["worktree"]) == EXIT_FAIL
        assert f"MODIFIED {MARKET}" in capsys.readouterr().out

    def test_staged_modification_fails(self, repo):
        (repo / MARKET).write_text('{"value": 2}\n')
        git(repo, "add", MARKET)
        assert main(["worktree"]) == EXIT_FAIL

    def test_deleted_prediction_not_listed_fails(self, repo, capsys):
        (repo / PREDICTION).unlink()
        assert main(["worktree"]) == EXIT_FAIL
        assert f"DELETED {PREDICTION}" in capsys.readouterr().out

    def test_deleted_and_listed_passes(self, repo):
        (repo / PREDICTION).unlink()
        retract(repo, PREDICTION)
        assert main(["worktree"]) == EXIT_OK

    def test_listing_does_not_allow_modification(self, repo):
        (repo / MARKET).write_text('{"value": 2}\n')
        retract(repo, MARKET)
        assert main(["worktree"]) == EXIT_FAIL

    def test_renamed_file_fails_as_deleted(self, repo, capsys):
        git(repo, "mv", MARKET, "market-data/renamed-atc.json")
        assert main(["worktree"]) == EXIT_FAIL
        assert f"DELETED {MARKET}" in capsys.readouterr().out

    def test_validation_out_of_scope(self, repo):
        (repo / VALIDATION).write_text('{"value": 2}\n')
        assert main(["worktree"]) == EXIT_OK

    def test_non_json_out_of_scope(self, repo):
        (repo / "market-data" / "README.md").write_text("changed\n")
        assert main(["worktree"]) == EXIT_OK

    def test_runs_from_subdirectory(self, repo, monkeypatch):
        (repo / MARKET).write_text('{"value": 2}\n')
        monkeypatch.chdir(repo / "predictions")
        assert main(["worktree"]) == EXIT_FAIL


# --- range mode ---


class TestRange:
    def test_modification_in_range_fails(self, repo):
        base = git(repo, "rev-parse", "HEAD")
        (repo / MARKET).write_text('{"value": 2}\n')
        head = commit_all(repo, "edit evidence")
        assert main(["range", base, head]) == EXIT_FAIL

    def test_addition_in_range_passes(self, repo):
        base = git(repo, "rev-parse", "HEAD")
        (repo / "predictions" / "2026-10-06-092800-full_day.json").write_text("{}\n")
        head = commit_all(repo, "new prediction")
        assert main(["range", base, head]) == EXIT_OK

    def test_retraction_read_from_head_commit(self, repo):
        base = git(repo, "rev-parse", "HEAD")
        (repo / MARKET).unlink()
        retract(repo, MARKET)
        head = commit_all(repo, "retract wrong capture")
        assert main(["range", base, head]) == EXIT_OK

    def test_uncommitted_retraction_is_ignored(self, repo):
        base = git(repo, "rev-parse", "HEAD")
        (repo / MARKET).unlink()
        head = commit_all(repo, "delete without retraction")
        retract(repo, MARKET)  # working tree only, not in head
        assert main(["range", base, head]) == EXIT_FAIL

    def test_zero_base_compares_with_parent(self, repo):
        (repo / MARKET).write_text('{"value": 2}\n')
        head = commit_all(repo, "edit evidence")
        assert main(["range", ZERO_SHA, head]) == EXIT_FAIL

    def test_unknown_base_is_git_error(self, repo, capsys):
        assert main(["range", "deadbeef" * 5, "HEAD"]) == EXIT_GIT_ERROR
        assert "[ERROR]" in capsys.readouterr().out

    def test_diverged_base_with_new_evidence_passes(self, repo):
        default_branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        git(repo, "checkout", "-q", "-b", "feature")
        (repo / "README.md").write_text("docs update\n", encoding="utf-8")
        head = commit_all(repo, "feature commit")

        git(repo, "checkout", "-q", default_branch)
        (repo / "market-data" / "2026-10-06-165800-atc.json").write_text("{}\n", encoding="utf-8")
        base = commit_all(repo, "base advanced with new evidence")

        assert main(["range", base, head]) == EXIT_OK


# --- pure helpers ---


class TestHelpers:
    def test_parse_retractions_ignores_comments_and_blanks(self):
        text = "# header\n\nmarket-data/a.json\n  predictions/b.json  # reason\n#x.json\n"
        assert parse_retractions(text) == {"market-data/a.json", "predictions/b.json"}

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            (MARKET, True),
            (PREDICTION, True),
            (VALIDATION, False),
            ("market-data/README.md", False),
            ("market-data/nested/x.json", False),
            ("reports/metrics.json", False),
        ],
    )
    def test_is_protected(self, path, expected):
        assert is_protected(path) is expected
