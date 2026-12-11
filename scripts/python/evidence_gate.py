"""Fail when a committed evidence file is modified or deleted (RFC 022).

Usage (from anywhere inside the repository):
    evidence_gate.py worktree            # HEAD vs working tree (intraday job, before commit)
    evidence_gate.py range BASE HEAD     # BASE vs HEAD (push / pull request)

Exit codes: 0 pass, 1 a protected file was modified or deleted, 2 git error.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path, PurePosixPath

PROTECTED_DIRS = ("predictions", "market-data")
RETRACTIONS = "integrity/retractions.txt"
ZERO_SHA = "0" * 40

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_GIT_ERROR = 2


def _git(root: Path, *args: str) -> str:
    """Run git in the repository root and return stdout."""
    result = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["git", *args],  # noqa: S607 — git is resolved from PATH on purpose
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def repo_root() -> Path:
    """Return the top-level directory of the current git repository."""
    return Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").strip())


def is_protected(path: str) -> bool:
    """Return True for a ``*.json`` file directly inside a protected folder."""
    posix = PurePosixPath(path)
    return posix.suffix == ".json" and posix.parent.as_posix() in PROTECTED_DIRS


def changed_protected(root: Path, base: str, head: str | None) -> list[tuple[str, str]]:
    """List (status, path) for protected files modified, deleted or retyped since ``base``.

    ``head=None`` compares against the working tree. When ``head`` is given, uses
    the three-dot range ``base...head`` (from their merge-base to ``head``) so
    commits landed on ``base`` after a PR branched off do not appear as deletions.
    ``--no-renames`` makes a rename show as a deletion of the old path instead of
    an ``R`` row.
    """
    rev = base if head is None else f"{base}...{head}"
    args = [
        "diff",
        "--no-renames",
        "--name-status",
        "--diff-filter=MDT",
        rev,
        "--",
        *PROTECTED_DIRS,
    ]
    rows: list[tuple[str, str]] = []
    for line in _git(root, *args).splitlines():
        status, _, path = line.partition("\t")
        if path and is_protected(path):
            rows.append((status[:1], path))
    return rows


def parse_retractions(text: str) -> set[str]:
    """Parse retraction paths: one per line; blank lines and ``#`` comments ignored."""
    paths: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            paths.add(line)
    return paths


def read_retractions(root: Path, head: str | None) -> set[str]:
    """Read the retraction list from the working tree, or from ``head`` when given."""
    if head is None:
        file = root / RETRACTIONS
        return parse_retractions(file.read_text(encoding="utf-8")) if file.is_file() else set()
    try:
        return parse_retractions(_git(root, "show", f"{head}:{RETRACTIONS}"))
    except subprocess.CalledProcessError:
        return set()  # file absent at head: nothing is retracted


def evaluate(rows: list[tuple[str, str]], retracted: set[str]) -> list[str]:
    """Return one failure message per protected change the rules do not allow."""
    failures: list[str] = []
    for status, path in rows:
        if status in {"M", "T"}:
            failures.append(f"MODIFIED {path}")
        elif status == "D" and path not in retracted:
            failures.append(f"DELETED {path} (not in {RETRACTIONS})")
    return failures


def run(base: str, head: str | None) -> int:
    """Check one comparison and print the result. Returns an exit code."""
    try:
        root = repo_root()
        if base == ZERO_SHA:  # first push of a branch: compare with the parent
            base = f"{head or 'HEAD'}~1"
        failures = evaluate(changed_protected(root, base, head), read_retractions(root, head))
    except subprocess.CalledProcessError as exc:
        print(f"[ERROR] git failed: {exc.stderr.strip() or exc}")
        return EXIT_GIT_ERROR
    except FileNotFoundError:
        print("[ERROR] git not found on PATH")
        return EXIT_GIT_ERROR

    span = f"{base[:12]} -> {'working tree' if head is None else head[:12]}"
    if failures:
        for message in failures:
            print(f"[FAIL] {message}")
        print(f"[FAIL] {len(failures)} committed evidence file(s) changed ({span})")
        return EXIT_FAIL
    print(f"[OK] No committed evidence file modified or deleted ({span})")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run the gate."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("worktree", help="compare HEAD with the working tree")
    range_parser = sub.add_parser("range", help="compare two commits")
    range_parser.add_argument("base")
    range_parser.add_argument("head")
    args = parser.parse_args(argv)

    if args.mode == "worktree":
        return run("HEAD", None)
    return run(args.base, args.head)


if __name__ == "__main__":
    sys.exit(main())
