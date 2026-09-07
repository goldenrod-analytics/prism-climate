"""The Conventional Commits rule, applied to the subject line.

Pull requests here are squash merged, so a pull request *title* becomes the commit subject on
`main`. One script checks both: the `commit-msg` hook passes a message file, CI passes the
pull request title with `--text`. These pin the grammar so the two can never drift apart.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_commit_subject.py"

# The sdist ships the package and its tests, not the repository's tooling, so `scripts/` is
# absent when the suite runs against the installed package. These test that tooling rather than
# anything a user installs, so they stand down there instead of dragging dev scripts into the
# distribution to satisfy themselves.
pytestmark = pytest.mark.skipif(
    not SCRIPT.exists(), reason="repository tooling; scripts/ is not shipped in the sdist"
)

TYPES = ["feat", "fix", "docs", "test", "refactor", "perf", "build", "ci", "chore", "revert"]


def check(subject: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--text", subject],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


@pytest.mark.parametrize("kind", TYPES)
def test_every_allowed_type_passes(kind: str) -> None:
    assert check(f"{kind}: say what changed").returncode == 0


def test_an_unknown_type_is_rejected() -> None:
    result = check("banana: do a thing")
    assert result.returncode == 1
    assert "banana" in result.stdout


def test_a_subject_with_no_type_is_rejected() -> None:
    """The house style before this rule. If it passes, the rule is doing nothing."""
    assert check("Refuse the lt dataset, which requirements said to from the start").returncode == 1


def test_a_scope_is_accepted() -> None:
    assert check("fix(store): normalize dashed dates").returncode == 0


@pytest.mark.parametrize("subject", ["feat!: drop the lt dataset", "feat(api)!: rename fetch"])
def test_a_breaking_change_marker_is_accepted(subject: str) -> None:
    assert check(subject).returncode == 0


def test_an_empty_description_is_rejected() -> None:
    assert check("fix:").returncode == 1


def test_a_missing_space_after_the_colon_is_rejected() -> None:
    assert check("fix:do a thing").returncode == 1


def test_the_pull_request_number_github_appends_is_tolerated() -> None:
    """A squash merge turns `fix: thing` into `fix: thing (#33)`. Re-checking a merged
    subject must not fail on the suffix GitHub added itself."""
    assert check("fix: normalize dashed dates (#33)").returncode == 0


def test_only_the_subject_is_judged(tmp_path: Path) -> None:
    """A commit body says whatever it needs to; the rule is about the first line."""
    msg = tmp_path / "COMMIT_EDITMSG"
    msg.write_text(
        "docs: record the decision\n\nNot a conventional line at all.\nNor this one.\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(msg)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0


def test_a_comment_line_is_not_mistaken_for_the_subject(tmp_path: Path) -> None:
    """`git commit` without -m hands over a file whose real subject may follow blanks, with
    the editor's `#` help text below it."""
    msg = tmp_path / "COMMIT_EDITMSG"
    msg.write_text(
        "\nfix: keep the guard honest\n\n# Please enter the commit message for your changes.\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(msg)], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0


def test_a_subject_longer_than_the_limit_is_rejected() -> None:
    assert check("feat: " + "x" * 200).returncode == 1


def test_a_long_but_allowed_subject_passes() -> None:
    """The house style runs long on purpose; 92 characters is a real example from `main`."""
    subject = (
        "feat: raise the Python floor to 3.12, record the fixture hash, and unify branch rules"
    )
    assert len(subject) <= 100
    assert check(subject).returncode == 0


@pytest.mark.parametrize("subject", ["fixup! fix: a thing", "Merge branch 'main' into topic"])
def test_git_generated_subjects_are_left_alone(subject: str) -> None:
    """`--fixup` and a local merge write their own subjects; failing them would block work
    the author did not phrase."""
    assert check(subject).returncode == 0
