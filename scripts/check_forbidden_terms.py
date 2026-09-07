#!/usr/bin/env python3
"""Pre-commit guard: block client names and business / IP-planning content.

Credentials are handled by gitleaks; this covers the *other* class of leak that must never enter
these (public-bound, permanent-history) repos — the customer's identity and the business behind the
work. See the team rule in CLAUDE.md ("Never commit client names ...").

Terms come from two places:
  * Generic business / IP phrases are baked in below. They are not sensitive, so committing them
    here is fine.
  * Client NAMES live in a local, git-ignored file (scripts/forbidden-terms.local), one term per
    line, so the names themselves never get committed. Copy scripts/forbidden-terms.local.example
    to that path and fill it in — per clone, since the file is not shared.

pre-commit passes the staged files as arguments. This scans them and exits non-zero (blocking the
commit) if any term appears, printing every file:line:term. It is a best-effort net for *exact*
strings; the LLM review (/audit-diff) is what catches paraphrases and framing.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Generic business / deal / IP-planning phrases — safe to keep in this committed file because they
# are not themselves sensitive. Tuned to phrases unlikely to appear innocently in technical docs.
BUSINESS_TERMS: list[str] = [
    "purchase order",
    "intellectual property",
    "statement of work",
    "current engagement",
    "IP benefit",
]

LOCAL_TERMS_FILE = "scripts/forbidden-terms.local"

# The audit's own files necessarily contain these phrases as data; never scan them. The test
# suite belongs here for the same reason: it feeds the guard a business phrase to prove the
# guard still bites, and scanning it would make that test impossible to commit.
SKIP_PATHS = {
    "scripts/check_forbidden_terms.py",
    "scripts/forbidden-terms.local",
    "scripts/forbidden-terms.local.example",
    ".claude/commands/audit-diff.md",
    "tests/test_forbidden_terms.py",
}


def load_local_terms(repo_root: Path) -> list[str]:
    """Read client names from the git-ignored local file, if it exists (one term per line, `#` for
    comments). Missing file is fine — the generic terms still run."""
    path = repo_root / LOCAL_TERMS_FILE
    if not path.exists():
        # Say so. The file is git-ignored and per-clone, so a fresh clone silently checked
        # nothing but the generic phrases below -- a guard that prints "Passed" while the
        # client-name half of it is switched off.
        print(
            f"warning: {LOCAL_TERMS_FILE} not found -- client names are NOT being checked. "
            f"Copy {LOCAL_TERMS_FILE}.example to that path and fill it in.",
            file=sys.stderr,
        )
        return []
    terms = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            terms.append(line)
    return terms


def build_pattern(terms: list[str]) -> re.Pattern[str]:
    """One case-insensitive, word-bounded alternation over every term."""
    alternation = "|".join(re.escape(t) for t in terms)
    return re.compile(rf"\b(?:{alternation})\b", re.IGNORECASE)


def scan_file(path: Path, pattern: re.Pattern[str]) -> list[tuple[int, str]]:
    """Return (line number, matched term) for every hit. Silently skips anything that isn't UTF-8
    text (binaries), so the guard never blocks on an unreadable file."""
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    hits = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in pattern.finditer(line):
            hits.append((lineno, match.group(0)))
    return hits


def main(argv: list[str]) -> int:
    repo_root = Path.cwd()
    terms = BUSINESS_TERMS + load_local_terms(repo_root)
    pattern = build_pattern(terms)

    findings: list[str] = []
    for arg in argv:
        rel = arg.replace("\\", "/")
        if rel in SKIP_PATHS:
            continue
        path = Path(arg)
        if not path.is_file():
            continue
        for lineno, term in scan_file(path, pattern):
            findings.append(f"  {rel}:{lineno}: {term!r}")

    if findings:
        print("Blocked: client name or business / IP-planning term found in staged content.")
        print("Remove it (history is permanent and these repos go public), or if it is a false")
        print("positive, adjust scripts/check_forbidden_terms.py. Hits:")
        print("\n".join(findings))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
