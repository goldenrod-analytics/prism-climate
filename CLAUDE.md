# CLAUDE.md

Guidance for Claude Code sessions working in this repository.

## What This Project Is

`prism-climate` is an unofficial Python client library for PRISM gridded climate data
(Oregon State University / NACSE). It fetches, stores, and normalizes PRISM grids into
documented `xarray` objects, with enough provenance to reproduce a result later. It is
published to PyPI.

It is one half of a two-package pair. Its sibling `gddkit` computes growing degree days from
what this package produces. The two never import each other; they are coupled only by a
written data contract (see `docs/requirements.md` §3). **This library must never compute
degree days** — that is `gddkit` — and must never add another data source.

**Read `docs/requirements.md` before making design decisions**, and the authoritative
`docs/context/prism-climate-handoff.md` behind it. `requirements.md` says *what* the library
must do; a later `docs/design.md` will say *how*. When a document and the code disagree, that
disagreement is a bug worth fixing — don't let it stand.

Two shared documents in **`docs/context/shared/`** own things this repo must not re-derive:
`packaging-handoff.md` (build backend, `pyproject.toml`, Trusted Publishing, CI, versioning, release
policy, repository hygiene) and `distribution-options.md` (the reasoning behind them). Read
`packaging-handoff.md` before touching packaging, and take repository status and release timing from
it rather than from anything here — one copy, so there is nothing to drift.

They are gitignored and shared with `gddkit` through a directory junction, so they are absent from a
fresh clone and have to be brought across by hand.

---

## Working Agreements

### Discuss the test list before writing tests

**This is the primary review gate.** Before writing test code for any feature or fix:

1. Present the list of test cases in prose — what will be covered, what is deliberately not
   covered, and which edge cases matter.
2. Wait for the human to approve or redirect.
3. Then write the tests, then the implementation.

The rationale: tests are the executable specification. If the test suite targets the right
functionality, the implementation follows. The human does not need to review every line of
implementation, but must always have a real conversation about what the tests are aiming at —
that conversation is where disagreements about intent surface, and it is far cheaper to
redirect a list than a file.

A test list is not a formality. It should be specific enough to disagree with: "handles bad
input" is useless; "a grid requested twice within 24 hours is served from the cache on the
second call, with no second network request" is reviewable.

This gate applies to every implementation task, including small ones. Skipping it because a
change "obviously only needs one test" is exactly the case where an unexamined assumption
slips through.

### Keep the documents current as decisions are made

Four documents, four jobs. A decision updates the one that owns it, in the same change that
makes the decision — not afterwards.

| Document | Owns | Update when |
| --- | --- | --- |
| `docs/requirements.md` | what the library must do and why | a capability, constraint, or the data contract changes |
| `docs/design.md` | how the code is organized and works | module layout, function signatures, or internals change |
| `CLAUDE.md` | how code gets written here | a boundary or convention changes |
| `README.md` | orientation for a newcomer | scope, status, or how to install and use it changes |

Decisions reached in review are recorded before the pull request merges. A decision that
lives only in a review thread is lost, and the document that contradicts it becomes actively
misleading — worse than no document.

When a decision reverses an earlier one, say so and say why. A reversal without its rationale
reads as an inconsistency for the next person to trip over.

### Follow TDD

Tests first, then implementation. The test list above *is* the plan for the red phase. Do not
write implementation code before its failing test exists.

### Do not claim something works without running it

Run the tests. Show the output. "Should work" and "the change is complete" are not
verification. If a step was skipped or a test fails, say so plainly.

### Write for the reader

All prose — docs, reviews, PR descriptions, commit messages, **and answers given in
conversation** — follows the writing style guide: plain language, no long noun strings, active
voice, and concrete examples rather than narrative alone. The guide is imported here, so every
session reads it rather than having to remember to open it:

@writing_style.md

`writing_style.md` is a copy from `goldenrod-analytics/house-style`, which holds the one version
shared by every Goldenrod repository. Change it there, not here; the copy here is overwritten by
the next sync.

---

## Hard Boundaries

These exist because violating them silently dissolves an architectural decision. If one seems
wrong, raise it — do not route around it.

### This repository owns PRISM access, and nothing downstream of it

- **Do** implement PRISM fetching (FTP first), storing, archive unpacking, and decoding to
  `xarray`. That is what this library is for.
- **Never compute degree days**, or any other derived agronomic value. That is `gddkit`. The
  failure mode this prevents: a helpful inline `calculate_gdd()` that works, gets depended on,
  and quietly makes the library boundary fictional.
- **Never add another data source** (gridMET, Daymet, HRRR, URMA, …). If a project needs one,
  it writes a thin adapter of its own. The data-source decision is settled: all PRISM.
- **Never infer units, the day boundary, or the CRS.** Read them from the data, or raise. PRISM
  serves °C and mm regardless of what its map graphics show; a PRISM "day" ends at 12Z, not
  local midnight. Guessing any of these silently corrupts a downstream degree-day sum.

### Download whole grids over FTP — never byte-range, never parallel

**Reversed 2026-08-29** (this was "download-and-cache only"): all files — grids *and* normals — now
come from PRISM's **FTP** tree (HTTPS mirror as fallback), which has no documented per-file rate
limit, and land in a **user-managed destination directory**, not a mandatory cache. The old boundary
rested entirely on the HTTP web service's twice-per-Pacific-day cap; the FTP/HTTPS file tree removes
that premise. What survives the reversal, and why:

- **Still whole-file, never byte-range.** No `/vsicurl`, `/vsizip`, partial-COG, or byte-range reads.
  A grid is a zipped COG fetched whole — foreclosed by the file's shape, not by the rate limit, so
  this stands. (Reading a bare COG read-only from object storage is a *deferred* capability, `docs/todo.md`,
  not a live fetch path.)
- **Files: FTP primary, HTTPS mirror fallback.** All files — grids *and* normals — come from PRISM's
  directory tree: FTP at `prism.oregonstate.edu` first, the HTTPS mirror at `data.prism.oregonstate.edu`
  when FTP can't connect. Neither is rate-limited. The web service (`services.nacse.org`) is
  **metadata-only** (`releaseDate`, `gridCount`) — the library never downloads a file there, because
  its `/data/get/` endpoint is the one path with the twice-per-day cap.
- **Fetch serially and politely.** Neither file path has a cap, but PRISM blocks by **IP address**,
  and a shared cloud egress address widens the blast radius — so stay serial, paced, and identified,
  reusing one FTP control connection rather than opening many. Any parallelism must be opt-in, capped,
  and loudly documented.
- **Never discard the ancillary files** in a grid package (`.info.txt`, `.stn.csv`, `.xml`, …). They
  are the evidence of which model run produced a grid.

See `docs/requirements.md` §2, §5–§6, and §9 ("Decisions on record") for the full reasoning and the recorded reversal.

### The store is a convenience now — but staleness is still correctness

The mandatory-cache rule is gone with the FTP swap (above): over FTP a miss costs latency, not the
ability to fetch that grid at all today, so the destination directory is an ordinary convenience — no
eviction, no size limits, the user manages it. **But which grid *vintage* the store serves still
changes a user's numbers with nothing in their code to show it.** So freshness is still decided by the
release-date service, **never** by re-downloading, and store-and-staleness logic is still treated as
numerical semantics. See `docs/requirements.md` §5.

### Never commit secrets, client data, or unvetted PRISM grids

- **The hooks run on the commit message too, not just the files.** A clean diff with a client
  named in the commit message used to pass, because the scan only ever saw staged files -- and
  a message cannot be edited once it is on a closed pull request. Enable both stages in a fresh
  clone: `pre-commit install --hook-type commit-msg`. Client names live in a git-ignored local
  file, so a clone without it checks only the generic phrases; the hook now says so rather than
  reporting a pass. **Nothing guards a pull request title, body, or comment** -- those never
  pass through git, so `/audit-diff` and care are what cover them.
- No credentials, tokens, or keys anywhere in the repo — including config or environment files
  checked into git. Releasing to PyPI uses Trusted Publishing via OIDC, so a long-lived PyPI
  token should not exist in the first place. Secret scanning runs as a pre-commit hook
  (`gitleaks`/`detect-secrets`), not as a discipline. **Write every commit as one a stranger will
  read.** This history is published eventually and there is no cleanup pass before that, so nothing
  here depends on what the repository's visibility happens to be today — the rule is the same either
  way, and it applies from the first commit.
- No client names, client-supplied data, or outputs derived from them — see above.
- **Default to synthetic test fixtures.** Do **not** commit a real PRISM grid (even a small
  cropped one) as a fixture without first verifying PRISM's terms permit redistribution — their
  terms require acknowledgment and the redistribution stance is unsettled. If a real grid is
  ever used, record the terms check in a comment beside it (`shared/packaging-handoff.md` §3).

---

## Conventions

- **Python.** Type hints throughout.
- **Pure logic stays pure.** Decoding, subsetting, and normalization take and return
  arrays/objects with no network calls, so they are testable without hitting PRISM. Keep the
  HTTP-and-cache layer separate from the transform layer — that separation is what lets most
  of the library be tested against synthetic fixture grid packages instead of the live service.
- **Provenance travels with the data.** Every output `DataArray` carries the provenance
  attributes in the data contract (`docs/requirements.md` §3). Do not drop them.

---

## Git

Trunk-based: feature branches and `main`.

### Commit subjects follow Conventional Commits

`type(optional scope)!: description`, at most 100 characters -- longer than the usual 72,
because subjects here are full sentences and the longest on `main` is 92. Types: `feat`,
`fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`, `revert`. A `!` marks a
breaking change. Scope is optional and its vocabulary is deliberately open.

**The pull request title is the one that counts.** Pull requests are squash merged, so the
title becomes the subject on `main` and the branch's own commit messages are discarded.
`scripts/check_commit_subject.py` is therefore run twice, from one rule set: the `commit-msg`
hook checks each local commit, and the `pr-title` workflow checks the title. Two tools would
drift; one script cannot.

Adopted 2026-09-07. Subjects before that date are not conventional and are left alone.

- Commit or push only when asked. If on `main`, branch first.
- `docs/context/shared/packaging-handoff.md` owns CI, versioning, and release policy for both
  packages — defer to it for the specifics rather than re-deriving them here.
- **Pull requests are squash merged**, by convention rather than by setting — all three merge
  methods are enabled. Each pull request becomes one commit on `main` whose message is its title
  and body, so write descriptions accordingly; they are the permanent record.

### Repository settings, for reference

**One ruleset holds all of this, and nothing else does.** The rules below live in a repository
ruleset named `protect main`, not on the older branch protection screen. Both systems were
active until 2026-09-07, each with its own list of required checks, and GitHub enforced the
union of the two. Raising the Python floor renamed a check, one list was updated, and pull
requests then blocked on a check that could never run again — with nothing in either screen
saying which list was at fault. The classic protection was deleted rather than corrected, so
there is one place to edit and nothing to keep in step. **When a check is renamed, the ruleset
is the thing to update.**

- **`main` is protected, with no bypass actors.** A direct push fails for everyone, admins
  included. "Branch first" is now enforced rather than remembered. Force-pushing and deleting
  are blocked too — but on `main` only. Feature branches take a `--force-with-lease` freely,
  which the stacked-rebase recipe below depends on.
- **CI must pass**: `lint`, `test` on 3.12 through 3.14, `sdist-roundtrip`, and `pr-title`,
  which holds the pull request title to Conventional Commits. That check runs only on pull
  requests, so it lives in its own workflow: a required check that gets skipped on a push
  would block every pull request forever.
- **A pull request is required. Approvals are not**, deliberately: the review gate here is the
  test-list conversation, which happens before code exists. Requiring a second human on a
  two-person repository would block on availability rather than improve review.
- **Branches are not required to be up to date with `main`**, so a branch created before another
  pull request merged is not blocked. That rule costs a full cycle to discover and buys little at
  this traffic.
- **Unresolved review threads block merge — and either the author or the reviewer may resolve
  them.** The block is deliberate: a thread is a specific question, and letting a pull request
  merge over one loses the answer. Who may clear it is the part worth stating, because the usual
  convention is that only the reviewer resolves, and that convention assumes more people than
  this repository has.

  Leaving it to the reviewer alone would put back exactly the dependency the approvals rule
  above declines to take on: one open thread, one person unavailable, and the work waits. So the
  author may resolve a thread on their own pull request once they have answered it. Answer
  first — resolving is not a way to clear the queue, and an unanswered thread that disappears is
  worse than one that blocks.
- **Merged branches are deleted.**

### Stacked pull requests still need a manual rebase

Deleting merged branches means GitHub retargets a stacked pull request to `main` on its own, so it
no longer sits pointing at a branch that is going nowhere. **That fixes noticing the problem, not
the problem.**

The upper branch still carries the lower branch's pre-squash commits, and squashing replaced those
with a single new commit on `main`. So `git rebase main` still tries to replay content that has
already landed and still conflicts on every commit of it.

Replay only your own commits instead, naming the old base explicitly — as a **commit**, not a
branch name. The old base is the branch that was just merged, and merged branches are deleted
here, so `origin/<old-base>` is gone the moment anyone runs `git fetch --prune`: naming it fails
in exactly the situation this recipe is for, and the failure reads like a typo rather than a
missing ref. The tip survives on the merged pull request:

```bash
git fetch origin
OLD=$(gh pr view <lower-pr-number> --json headRefOid --jq .headRefOid)
git rebase --onto origin/main "$OLD" <your-branch>
git push --force-with-lease origin <your-branch>
```

Check the resulting diff before merging: it should list only the files your branch actually
touched. If the lower branch's files are in it, the replay picked up commits that already landed.
