# RFC: Evidence Integrity Gate

**Status:** Accepted (phases 1-2 implemented 2026-12-11; phase 3 manual check pending)  
**Version:** v01  
**Date:** 2026-12-11  
**Scope:** `predictions/`, `market-data/`, `integrity/` (new), `scripts/python/evidence_gate.py` (new), `.github/workflows/intraday-pipeline.yml`, `.github/workflows/evidence-gate.yml` (new)

## 1. Problem

Committed files in `predictions/` and `market-data/` are the record of what the pipeline predicted and what the market did. Git records every change to them, but nothing stops a change. RFC 021 ([021-rfc-truth-artifact-addressing-v01.md](021-rfc-truth-artifact-addressing-v01.md)) stops a malformed artifact from being scored. It does not stop a committed artifact from being edited or deleted later.

Exposures:

- A pipeline step rewrites a committed file. `jsonld_enricher.py` today rewrites only files that lack `@context`/`@type` (lines 70-72), so committed files are safe now; a future change to it or to a capture script would not be caught.
- A rerun of a capture script overwrites a committed file.
- A human push to `main` edits or deletes an evidence file. The intraday workflow ignores pushes to these folders (`paths-ignore`), so no check runs.

## 2. Goals

1. Fail any CI run in which a committed file under `predictions/` or `market-data/` is modified or deleted.
2. Keep deletion of a wrong artifact possible, recorded in the same commit (repository rule: wrong evidence is deleted, never edited).
3. No new data format, no new dependency. One script, standard library plus the `git` CLI.

## 3. Non-goals

- `validation/`: validation records are derived from predictions and market data, and `validation_engine.py` rewrites them on every run (`observationDate` is set to now, lines 157-158). They are out of scope, as `reports/` is.
- Preventing history rewrites (force-push to `main`). That needs branch protection, a GitHub setting outside this repository (§9).
- Proving who wrote a file. No signatures.
- A hash chain or ledger. Rejected (§10).

## 4. Threat Model

In scope: an accidental modification or deletion of a committed evidence file, by a pipeline step, a rerun, or a human commit pushed to `main` or proposed in a pull request.

Out of scope: a writer who rewrites history; a commit that edits the gate script or its workflow at the same time as an evidence file. Both are covered only by branch protection and review (§9).

## 5. Mechanism

Protected files: `predictions/*.json` and `market-data/*.json` that exist in the base commit. New files are additions and always pass.

The script `scripts/python/evidence_gate.py` compares two git states and lists protected paths that were modified, deleted, or changed type. It runs `git diff --no-renames --name-status --diff-filter=MDT <base> [<head>] -- predictions market-data` and keeps paths ending in `.json`. `--no-renames` is required: by default git reports a rename as `R`, which would let a renamed evidence file pass. With it, the old path shows as `D`. Status `T` (type change) counts as modified.

| Mode | Where | Base | Head |
|---|---|---|---|
| `worktree` | Intraday workflow, after enrichment, before commit | `HEAD` | working tree |
| `range` | New workflow on push to `main` and on pull requests | push: `github.event.before`; PR: base SHA | `HEAD` |

Rules, applied to each listed path:

1. Status `M` or `T`: fail.
2. Status `D`: pass only if the path is listed in `integrity/retractions.txt` at the head state (the working tree in `worktree` mode). Otherwise fail.

The script prints one line per failing path (`MODIFIED <path>` or `DELETED <path> (not in integrity/retractions.txt)`) and exits 1 if any path fails, 0 otherwise. A git error exits 2.

In `range` mode, if the base is the all-zero SHA (first push of a branch), the base is `HEAD~1`.

Line endings: `.gitattributes` sets `* text=auto eol=lf`, so git compares normalised content on every OS. The script adds no normalisation.

## 6. Retraction

`integrity/retractions.txt` is a plain text file: one repo-relative POSIX path per line, `#` starts a comment. To delete a wrong artifact, the operator deletes the file and adds its path to `retractions.txt` in the same commit, with the reason in the commit message. Lines are never removed from `retractions.txt`.

## 7. Pipeline Placement

`intraday-pipeline.yml`:

1. Existing capture and validation steps, then `jsonld_enricher.py`.
2. **New step** `uv run scripts/python/evidence_gate.py worktree`, with the same `if:` guard as the enrichment step. A failure stops the job before the commit step.
3. Commit step: remove `|| true` from the `find ... git add` line (line 115), so a staging failure stops the job instead of pushing a partial commit.

`evidence-gate.yml` (new): triggers on `push` to `main` and on `pull_request`; checks out with `fetch-depth: 0`; runs `evidence_gate.py range <base> HEAD`. Pushes made by the intraday bot with `GITHUB_TOKEN` do not trigger workflows, which is why the `worktree` step in the intraday job is needed.

Pre-commit: no change. Gate tests run in the existing `uv run pytest` step.

## 8. Failure Semantics

- A failing gate stops the intraday job before commit. That run's new captures are not committed; the next scheduled run starts from a fresh checkout and captures again if still inside its window. The repository maintainer resolves the cause.
- A failing `range` check marks the push or pull request red. It does not revert the push; the maintainer reverts or adds the retraction.

## 9. Manual Settings (outside the repository)

Branch protection on `main` (block force-push, require the `evidence-gate` check on pull requests) closes the history-rewrite gap in §4. It is a GitHub setting. This RFC recommends it and cannot enforce or verify it.

## 10. Alternatives Considered

| Alternative | Why not chosen |
|---|---|
| Hash-chained ledger (`integrity/ledger.jsonl`, `prevHash`/`entryHash`) | Rejected by author. Governance rule 010 ([010-lean-psi-validator-governance.md](../../.claude/rules/010-lean-psi-validator-governance.md)) prohibits complex ledger structures. The chain's only extra protection is against editing ledger lines, which needs the same repo write access that git already records. |
| Flat per-file hash manifest (no chain) | Duplicates what git stores. Needs a seal step, a baseline, and handling of every rewrite. |
| Sealing `validation/` with a canonical-payload hash | Rejected by author. A second hash definition for derived data. |
| Idempotent validation write | Rejected by author for v01. Changes `validation_engine.py` to protect derived data. |
| Signed commits or tags | Proves authorship, not immutability. Key management in Actions. |
| Single `truth_ledger.jsonl` data model ([gap analysis 009](../02_research_reports/009-lean-architecture-and-data-truth-gap-analysis-v01.md)) | Large change to the evidence layout with no integrity gain. |

## 11. Tests

File: `tests/python/test_evidence_gate.py`. Each test builds a temporary git repository with `git init` in `tmp_path` and commits fixture files.

1. Working tree unchanged: exit 0.
2. New file added under `market-data/`: exit 0.
3. Committed `market-data/*.json` modified: exit 1, names the file.
4. Committed `predictions/*.json` deleted, not listed: exit 1.
5. Committed file deleted and listed in `integrity/retractions.txt`: exit 0.
6. `validation/*.json` modified: exit 0 (out of scope).
7. Non-JSON file (`market-data/README.md`) modified: exit 0.
8. `range` mode across two commits: modification in the range fails; addition passes.
9. `range` mode with all-zero base uses `HEAD~1`.
10. Comment and blank lines in `retractions.txt` are ignored.
11. Committed `market-data/*.json` renamed (`git mv`): exit 1, old path reported as deleted.

## 12. Implementation Plan

| Phase | Files | Action | Checkpoint |
|---|---|---|---|
| 1 | `scripts/python/evidence_gate.py` | Create | `uv run pytest tests/python/test_evidence_gate.py`, ruff, black, mypy pass |
| 1 | `tests/python/test_evidence_gate.py` | Create | (same) |
| 1 | `integrity/retractions.txt` | Create (header comment only) | (same) |
| 2 | `.github/workflows/intraday-pipeline.yml` | Modify: add gate step; remove `\|\| true` at line 115 | `uv run python scripts/python/validate_workflow.py` passes |
| 2 | `.github/workflows/evidence-gate.yml` | Create | Workflow runs green on the PR that adds it |
| 3 | none | Manual check on a branch: modify one committed market file, push, confirm `evidence-gate` fails; revert | Recorded in §15 |

The script defines its own constants (protected folders, retraction path) and does not import `validation_engine.py`, which imports pandas at module level.

## 13. Acceptance Criteria

- Modifying or deleting (without retraction) a committed `predictions/*.json` or `market-data/*.json` fails both modes.
- A listed retraction passes.
- The intraday bot commit of new files passes.
- RFC 021 resolver behaviour is unchanged; the full test suite passes.

## 14. Review Log

- Gemini 3.1 lite (run 001) and Gemini 3.5 lite (run 002) reviewed the earlier hash-chain draft. Their accepted findings (line endings, canonical JSON, retract command, re-seal guard) applied to the chain and no longer apply; line endings are handled by `.gitattributes`.
- Goldfish review (stages 5-9, 2026-12-11; reports in `.tmp/goldfish/022/`) found the chain conflicts with rule 010, `validation/` is rewritten every run, alternatives were not compared, and the hash input count was wrong. Author decisions: replace the chain with this git gate; exclude `validation/` from v01.

## 15. Frozen Scope (2026-12-11)

The author chose the git gate (replacing the hash chain) and excluded `validation/`, then left the build decision to the implementer.

**Shipped (phases 1-2):**

- `scripts/python/evidence_gate.py`: `worktree` and `range` modes, `--no-renames`, retraction list, exit codes 0/1/2.
- `tests/python/test_evidence_gate.py`: 24 tests against real temporary git repositories, covering every case in §11 plus staged edits, a retraction that does not permit modification, a retraction present only in the working tree, and running from a subdirectory.
- `integrity/retractions.txt`: header only.
- `intraday-pipeline.yml`: gate step after enrichment; `2>/dev/null || true` removed from the `find ... git add` line.
- `evidence-gate.yml`: new workflow on push to `main` and pull requests.
- `validate_workflow.py`: fails if the order enrichment → gate → commit is broken, so the gate cannot be dropped silently. Runs in pre-commit and CI.

**Verified:** full suite 177 passed; ruff, black, mypy, `validate_docs.py`, `validate_workflow.py` pass; both workflows parse as YAML; the gate passes on the current working tree. Run over `HEAD~20..HEAD`, it reports 41 evidence files deleted in September 2026 with no retraction record. Those deletions predate this RFC and are not re-checked; the result shows the gate catches the case it was built for.

**Pending:** phase 3 (deliberate modification on a branch, confirm `evidence-gate` fails in GitHub Actions). The `GITHUB_TOKEN` no-retrigger behaviour and pull-request SHA handling are verified only by reasoning until that run.

**Deferred:** protecting `validation/`; branch protection (manual, §9); CODEOWNERS for the gate script and workflow; a pre-commit gate.

**Rejected:** hash-chained ledger, flat hash manifest, canonical-payload hash, signed commits, single truth ledger (§10); alerting on gate failure; scalability work.
