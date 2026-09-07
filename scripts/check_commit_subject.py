#!/usr/bin/env python3
"""Check a subject line against Conventional Commits.

Pull requests here are squash merged, so the pull request *title* is what becomes the commit
subject on `main` -- the local commit messages are discarded. Checking only one of the two
would leave the history that survives unguarded, so one script serves both:

  * the `commit-msg` hook passes the message file, and
  * CI passes the pull request title with `--text`.

Same rules from one place, so the two cannot drift apart.

The grammar is `type(optional scope)!: description`. Scope vocabulary is deliberately open --
a fixed list would be guessing at the module names. Prose quality is `writing_style.md`'s job,
not a regex's: this checks the shape of the line and nothing about how it reads.
"""

from __future__ import annotations

import re
import sys

TYPES = [
    "feat",  # a capability a caller can see
    "fix",  # a defect in released behaviour
    "docs",  # documentation only
    "test",  # tests only
    "refactor",  # behaviour unchanged
    "perf",  # faster, behaviour unchanged
    "build",  # packaging, dependencies, the build backend
    "ci",  # workflows and hooks
    "chore",  # everything else that is not the above
    "revert",  # undoing an earlier change
]

# Longer than the conventional 72: subjects here are full sentences on purpose, and the longest
# on `main` is 92 characters. This catches a runaway without rewriting how the team writes.
MAX_LENGTH = 100

# `git commit --fixup`, `--squash` and a local merge write their own subjects. The author did
# not phrase them, so failing them would block work rather than improve a message.
GENERATED_PREFIXES = ("fixup!", "squash!", "amend!", "Merge ", 'Revert "')

# A squash merge appends the pull request number, so a merged subject is `fix: thing (#33)`.
# Strip it before judging, or re-checking anything on `main` fails on GitHub's own suffix.
PR_NUMBER_SUFFIX = re.compile(r"\s*\(#\d+\)$")

PATTERN = re.compile(
    rf"^(?P<type>{'|'.join(TYPES)})"
    r"(?:\((?P<scope>[^()\n]+)\))?"
    r"(?P<breaking>!)?"
    r": (?P<description>.+)$"
)


def subject_of(text: str) -> str:
    """The first line that is neither blank nor an editor comment. `git commit` without `-m`
    hands over a file whose subject can sit below a blank line, with `#` help text under it."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return ""


def problem_with(subject: str) -> str | None:
    """The reason this subject is not acceptable, or None if it is."""
    if not subject:
        return "the commit message is empty"
    if subject.startswith(GENERATED_PREFIXES):
        return None

    subject = PR_NUMBER_SUFFIX.sub("", subject)

    if len(subject) > MAX_LENGTH:
        return f"the subject is {len(subject)} characters; the limit is {MAX_LENGTH}"
    if not PATTERN.match(subject):
        return "the subject does not read `type(optional scope)!: description`"
    return None


def main(argv: list[str]) -> int:
    if argv[:1] == ["--text"]:
        subject = subject_of("\n".join(argv[1:]))
    elif argv:
        try:
            subject = subject_of(open(argv[0], encoding="utf-8").read())
        except OSError as exc:
            print(f"could not read {argv[0]}: {exc}", file=sys.stderr)
            return 1
    else:
        print("usage: check_commit_subject.py (--text SUBJECT | MESSAGE_FILE)", file=sys.stderr)
        return 1

    problem = problem_with(subject)
    if problem is None:
        return 0

    print(f"Blocked: {problem}.")
    print(f"  subject: {subject}")
    print()
    print("Conventional Commits: `type(optional scope)!: description`, at most")
    print(f"{MAX_LENGTH} characters. `!` marks a breaking change.")
    print(f"Types: {', '.join(TYPES)}")
    print()
    print("  feat: let fetch take several elements in one call")
    print("  fix(store): normalize dashed dates in Destination.remove")
    print("  docs!: drop the lt dataset from the contract")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
