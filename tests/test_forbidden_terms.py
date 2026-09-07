"""The guard that keeps client names and business content out of these repos.

`scripts/check_forbidden_terms.py` is a pre-commit hook, so its failure mode is quiet: if it
stops matching, commits keep succeeding and nothing says the net is gone. These pin the
matching rules, the paths it must not scan, and the two ways it can degrade.

No real client name appears here. Each test writes a synthetic term list into a temporary
directory and runs the script with that directory as the working tree, which is where the
script looks for `scripts/forbidden-terms.local`.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_forbidden_terms.py"

# The sdist ships the package and its tests, not the repository's tooling, so `scripts/` is
# absent when the suite runs against the installed package. These test that tooling rather than
# anything a user installs, so they stand down there instead of dragging dev scripts into the
# distribution to satisfy themselves.
pytestmark = pytest.mark.skipif(
    not SCRIPT.exists(), reason="repository tooling; scripts/ is not shipped in the sdist"
)


def run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throwaway working tree carrying a synthetic client-name list."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "forbidden-terms.local").write_text(
        "# synthetic, not a real client\nAcmeCorp\nbluejay\n", encoding="utf-8"
    )
    return tmp_path


def test_a_client_name_blocks_the_commit(repo: Path) -> None:
    (repo / "notes.md").write_text("The AcmeCorp pipeline reads these grids.\n", encoding="utf-8")
    result = run(repo, "notes.md")
    assert result.returncode == 1
    assert "notes.md:1" in result.stdout
    assert "AcmeCorp" in result.stdout


def test_a_business_phrase_blocks_without_any_local_list(tmp_path: Path) -> None:
    """The baked-in phrases work on a clone that never made the local file."""
    (tmp_path / "deal.md").write_text("Signed the statement of work today.\n", encoding="utf-8")
    result = run(tmp_path, "deal.md")
    assert result.returncode == 1
    assert "statement of work" in result.stdout


def test_ordinary_technical_prose_passes(repo: Path) -> None:
    (repo / "clean.md").write_text("PRISM serves degrees Celsius and millimetres.\n", "utf-8")
    assert run(repo, "clean.md").returncode == 0


def test_matching_ignores_case(repo: Path) -> None:
    (repo / "shout.md").write_text("ACMECORP wants the grids.\n", encoding="utf-8")
    assert run(repo, "shout.md").returncode == 1


def test_a_term_inside_a_longer_word_is_not_a_hit(repo: Path) -> None:
    """Word-bounded, so a real word that happens to contain a term does not false-alarm."""
    (repo / "birds.md").write_text("The bluejays nested near the station.\n", encoding="utf-8")
    assert run(repo, "birds.md").returncode == 0


def test_the_guard_does_not_scan_its_own_files(repo: Path) -> None:
    """The script and the term list necessarily contain the terms; scanning them would make
    every commit that touches them impossible."""
    (repo / "scripts" / "check_forbidden_terms.py").write_text("AcmeCorp\n", encoding="utf-8")
    result = run(repo, "scripts/check_forbidden_terms.py", "scripts/forbidden-terms.local")
    assert result.returncode == 0


def test_a_binary_file_is_skipped_rather_than_crashing(repo: Path) -> None:
    (repo / "grid.tif").write_bytes(b"\x89\xff\xfe\x00\x01binary")
    assert run(repo, "grid.tif").returncode == 0


def test_a_commit_message_is_scanned_like_any_other_file(repo: Path) -> None:
    """The regression this suite exists for: a clean diff with the client named in the
    commit message used to pass, because the hook only ever saw files."""
    msg = repo / "COMMIT_EDITMSG"
    msg.write_text(
        "fix: promote per-date provenance\n\nIn the AcmeCorp pipeline this is the healing path.\n",
        encoding="utf-8",
    )
    result = run(repo, "COMMIT_EDITMSG")
    assert result.returncode == 1
    assert "AcmeCorp" in result.stdout


def test_a_missing_local_list_says_so(tmp_path: Path) -> None:
    """A fresh clone has no local list, so client names are not being checked at all. Clean
    content still passes -- but the hook has to say the net is off rather than print `Passed`."""
    (tmp_path / "clean.md").write_text("Nothing sensitive here.\n", encoding="utf-8")
    result = run(tmp_path, "clean.md")
    assert result.returncode == 0
    assert "forbidden-terms.local" in result.stderr
    assert "not being checked" in result.stderr.lower()


def test_no_warning_once_the_local_list_exists(repo: Path) -> None:
    (repo / "clean.md").write_text("Nothing sensitive here.\n", encoding="utf-8")
    assert run(repo, "clean.md").stderr == ""
