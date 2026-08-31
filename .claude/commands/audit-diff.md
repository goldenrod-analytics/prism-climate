---
description: Audit the diff for writing-style violations and client / business-IP leaks
argument-hint: "[branch]  — add 'branch' to audit the whole branch vs main instead of staged changes"
---

Audit the current changes for two things before they are committed. **Report findings only — do not
edit any files.** You are the fuzzy net that catches what the deterministic pre-commit hook cannot:
paraphrases and framing, not just exact strings.

Scope:
- Default: the staged changes. Run `git diff --cached`.
- If `$ARGUMENTS` contains `branch`: the whole branch. Run `git diff main...HEAD`.

**Check 1 — writing style.** Read `writing_style.md` and flag where the changed prose breaks it:
noun stacks (three or more stacked modifiers), passive voice, long-winded phrasing, and bare
document-label references (for example `§2`, `F4`, `#6`) that do not say what they mean inline.

**Check 2 — client / business-IP leakage.** Flag any mention of a client or customer name or its
subject-matter domain (the consumer project and what it is about), and any business-strategy or
IP-planning content — release-timing reasoning, deal terms, pricing, proposals, or the argument for
when to publish. A neutral pointer to a private document is fine; its contents are not. These repos
are bound to be public and their history is permanent, so this is a confidentiality matter, not a
style preference.

Report as a list, each item `file:line — what's wrong — suggested fix`. Group by check. If a change
is clean on both, say so plainly. Then stop — make no edits.
