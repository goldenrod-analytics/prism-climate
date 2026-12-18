# CLAUDE.md

Guidance for Claude Code sessions working in this repository.

The working agreements and writing style shared by every Goldenrod repository come first. Both are
copies from `goldenrod-analytics/house-style`; change them there, not here.

@working_agreements.md
@writing_style.md

---

## What This Project Is

`prism-climate` is an unofficial Python client library for PRISM gridded climate data
(Oregon State University / NACSE). It fetches, stores, and normalizes PRISM grids into
documented `xarray` objects, with enough provenance to reproduce a result later.

It is one half of a two-package pair. Its sibling `gddkit` computes growing degree days from
what this package produces. The two never import each other; they are coupled only by a
written data contract (see `docs/requirements.md` §3). **This library must never compute
degree days** — that is `gddkit` — and must never add another data source.

**Read `docs/requirements.md` before making design decisions**, and the authoritative
`docs/context/prism-climate-handoff.md` behind it. `requirements.md` says *what* the library
must do; `docs/design.md` says *how*.

Two shared documents in **`docs/context/shared/`** own things this repo must not re-derive:
`packaging-handoff.md` (build backend, `pyproject.toml`, Trusted Publishing, CI, versioning, release
policy, repository hygiene) and `distribution-options.md` (the reasoning behind them). Read
`packaging-handoff.md` before touching packaging, and take repository status and release timing from
it rather than from anything here — one copy, so there is nothing to drift.

They are gitignored and shared with `gddkit` through a directory junction, so they are absent from a
fresh clone and have to be brought across by hand.

### The documents, and what each owns

A decision updates the document that owns it, in the same change that makes the decision.

| Document | Owns | Update when |
| --- | --- | --- |
| `docs/requirements.md` | what the library must do and why | a capability, constraint, or the data contract changes |
| `docs/design.md` | how the code is organized and works | module layout, function signatures, or internals change |
| `CLAUDE.md` | how code gets written here | a boundary or convention changes |
| `README.md` | orientation for a newcomer | scope, status, or how to install and use it changes |

---

## Hard Boundaries

These add to the shared boundaries in `working_agreements.md`. They exist because violating them
silently dissolves an architectural decision. If one seems wrong, raise it — do not route around it.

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

### Commit checks, secrets, and why PRISM grids are not committed

These add to "Never commit secrets or client information" in `working_agreements.md`.

- **This repository has no check for client names or personal information of its own.** That
  protection lives on the maintainers' machines: a machine-wide git hook (`machine_commit_check.md`
  in `house-style`) checks every commit, message included, in every repository, then runs the
  repository's own checks. Its list of names stays on the machine, so it never has to be in a clone.
  An outside contributor has nothing to set up and nothing that blocks them.

  **This replaced a per-repository guard on 2026-12-17.** That guard read its names from a
  git-ignored file in each clone. When the file was missing it warned and then passed, and
  pre-commit shows nothing from a hook that passes, so a clone without the file checked no names
  while reporting success. Making it refuse instead would have blocked every outside contributor
  once the repository is public, because they cannot have the list. Clones made before then may
  still hold `scripts/forbidden-terms.local`; it stays git-ignored, and can be deleted.
- **`.pre-commit-config.yaml` runs the checks every contributor needs**: ruff, gitleaks
  (credentials), the whitespace and file-size checks, and the Conventional Commits subject check.
  On a machine with the machine-wide hook, install them with the global setting hidden, for both
  stages: `GIT_CONFIG_GLOBAL=/dev/null uv run pre-commit install --hook-type pre-commit --hook-type
  commit-msg`. The machine hook works through git's global `core.hooksPath`, and plain
  `pre-commit install` refuses to run while that is set. Once installed, both run on every commit:
  the machine's check first, then these.
- **Nothing checks a pull request title, body, or comment.** Those never pass through git, so
  `/audit-diff` and care are what cover them.
- **Naming the pest and the region is allowed**, as `working_agreements.md` says. This repository
  used to forbid them; that was dropped on 2026-12-17.
- **Secret scanning runs as a pre-commit hook** (`gitleaks`/`detect-secrets`), not as a discipline.
  Releasing to PyPI will use Trusted Publishing via OIDC, so a long-lived PyPI token should never
  exist. The Zenodo token that archives releases is the one deliberate exception, because Zenodo
  offers no equivalent. It lives in GitHub's encrypted settings, never in a file
  (`packaging-handoff.md` §8).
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

The shared Git practice is in `working_agreements.md`. What follows is specific to this repository.

`docs/context/shared/packaging-handoff.md` owns CI, versioning, and release policy for both
packages — defer to it for the specifics rather than re-deriving them here.

### Commit subjects follow Conventional Commits

`type(optional scope)!: description`, at most 100 characters -- longer than the usual 72,
because subjects here are full sentences and the longest on `main` is 92. Types: `feat`,
`fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`, `revert`. A `!` marks a
breaking change. Scope is optional and its vocabulary is deliberately open.

**The pull request title is the one that usually counts.** Most pull requests are squash merged, so
the title becomes the subject on `main` and the branch's own commit messages are discarded. A rebase
merge keeps the branch's commits instead, and those were checked one by one when they were made.
`scripts/check_commit_subject.py` is therefore run twice, from one rule set: the `commit-msg`
hook checks each local commit, and the `pr-title` workflow checks the title. Two tools would
drift; one script cannot.

Adopted 2026-09-07. Subjects before that date are not conventional and are left alone.

### Repository settings, for reference

The reasons behind these defaults are in `working_agreements.md`. This records what is actually set
here.

**One ruleset holds all of this, and nothing else does.** The rules below live in a repository
ruleset named `protect main`, not on the older branch protection screen. Both systems were
active until 2026-09-07, each with its own list of required checks, and GitHub enforced the
union of the two. Raising the Python floor renamed a check, one list was updated, and pull
requests then blocked on a check that could never run again — with nothing in either screen
saying which list was at fault. The classic protection was deleted rather than corrected, so
there is one place to edit and nothing to keep in step. **When a check is renamed, the ruleset
is the thing to update.**

- **`main` is protected, with no bypass actors.** A direct push fails for everyone, admins
  included. Force-pushing and deleting are blocked too — but on `main` only. Feature branches
  take a `--force-with-lease` freely, which the stacked-rebase recipe in `working_agreements.md`
  depends on.
- **CI must pass**: `lint`, `test` on 3.12 through 3.14, `sdist-roundtrip`, and `pr-title`,
  which holds the pull request title to Conventional Commits. That check runs only on pull
  requests, so it lives in its own workflow: a required check that gets skipped on a push
  would block every pull request forever.
- **A pull request is required. Approvals are not.**
- **Branches are not required to be up to date with `main`**, so a branch created before another
  pull request merged is not blocked. That rule costs a full cycle to discover and buys little at
  this traffic.
- **Unresolved review threads block merge, and either the author or the reviewer may resolve
  them.** The author answers first.
- **Merged branches are deleted.**
- **All three merge methods are enabled.** Squash is the default by convention, and rebase merge is
  for branches whose commits record separate decisions.
