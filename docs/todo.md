# To do

Work that is outstanding, and work deliberately held back. Split out of `requirements.md` §9,
which now keeps only the decisions already taken — a requirements document says what the library
must do, and a list of what is not done yet ages on a different clock.

Three kinds of item, and the difference matters:

- **Still to do** — intended for 0.1. Not done yet.
- **Blocked on a decision** — the information exists; somebody has to choose.
- **Deferred** — features the library would take, deliberately held out of 0.1. Each records why
  and what it waits on, so a deferral is never a bare mention.

Nothing here is a non-goal. Those are `requirements.md` §8, and they are out of scope on
principle rather than on timing.

---

## Still to do

1. **Claim the PyPI name and configure the pending Trusted Publishers** on PyPI *and* TestPyPI, keyed
   on the four constants that must never change once the publisher is configured (§10, packaging §2):
   org `goldenrod-analytics`, repo `prism-climate`, workflow `publish.yml`, environment `pypi`.
2. **Release timing** — governed by the release policy in `packaging-handoff.md` (and the private
   `distribution-options.md`). The name is claimed with a real, minimal, tested `0.1.0`, **not** a
   placeholder squat.

3. **Harden `prism_climate.testing` before 1.0.** The fixture builders were published in a
   deliberately half-finished state, so downstream integration work could stop faking at its own
   seam. What was done now is the part that is expensive later: the parameter names and the
   return type, because changing those after people import them costs a release and a changelog
   entry. What was left, because adding it later breaks nobody:

   - **Input validation.** Pass a 1-D array, or a date as `"2025-05-01"` where a token is
     wanted, and you currently get a traceback out of `rasterio` rather than a message naming
     what you did wrong. This is a real cost, accepted for a deadline, not an oversight.
   - **Docstrings written for a stranger** — someone who has never seen PRISM's package layout,
     rather than someone who already knows what a `.stn.csv` is.
   - **Tests of the builders themselves.** They are currently exercised only through the tests
     that happen to use them, plus a handful of direct checks; each parameter is not pinned.

A third build task, `tests/test_day_boundary.py`'s real assertions, waits on the decode modules and is
tracked in the build sequence (§11), not here.

---

4. **Settled 2026-09-02 — `GridUnavailable` says what it means now.** Raised by a downstream
   integrator who asked whether the error conflated "PRISM never published this day" with "the
   transfer failed". Both premises turned out to be false, and removing them left a better
   question, which is now answered.

   **What was wrong.** The docstring said "or none after retries" — never true; both transports
   raise `TransientError` on retry exhaustion. It said "a gap in PRISM's record" — a condition
   that does not occur; the record has none (findings §7). And the `IncompleteFetch` message told
   callers "PRISM has no grid for N of the M requested", asserting the false thing outright.

   **What was decided.** The name stays. "Unavailable" is accurate for *the file tree would not
   serve it*, and renaming a public error breaks a caller's `except` for cosmetic gain. What
   changed is that the docs and messages now say that, and only that: two anomalies remain — a
   request built wrong, or a fault in the tree or mirror. Unpublished dates are capped off before
   a fetch attempts them and never raise.

   It stays a `PermanentError`. A tree fault may clear, so "permanent" is not strictly true of
   it — but the two cases are indistinguishable at the point of failure, and classifying them as
   transient would have the transport retry a request that is simply wrong. Nothing retries this
   for you, deliberately; a later re-run resumes where the fetch left off.

   **What is left, as a separate and smaller question.** The systematic case — five consecutive
   absences — raises a plain `GridUnavailable` with a distinguishing message. "Your request is
   wrong" and "one date was not served" are different failures a caller might handle
   differently, and telling them apart currently means matching on the message. A distinct type
   would fix that. Not built: it is error granularity rather than naming, and nobody has asked
   for it.
A third build task, `tests/test_day_boundary.py`'s real assertions, waits on the decode modules and is
tracked in the build sequence (§11), not here.

---

4. **What should `GridUnavailable` actually be? — open, reframed 2026-09-02.** Raised by a
   downstream integrator building a multi-decade backfill, who asked whether the error conflates
   "PRISM never published this day" with "the transfer failed". Two premises turned out to be
   false, and removing them leaves a better question than the one asked.

   **It is not a failed transfer.** Both transports retry with backoff and raise
   `TransientError` when the attempts run out (`_fetch.py`); `GridUnavailable` is raised in
   exactly two places, an FTP `550` and an HTTP `404`. The docstring said "or none after
   retries", which was never true and is what prompted the question. Corrected.

   **And there are no gaps in PRISM's record.** `probe_record_completeness.py` enumerated every
   date of six years for `tmax` and of 1981 for all seven elements: every one is served
   (findings.md §7). The requirements clause claimed "a future date, **or a gap in PRISM's
   record**"; that was an assumption written at the start and never checked. Corrected.

   **So what is left is three conditions, and the name fits none of them well:**

   1. a date not published yet — recurring daily, but "not yet" rather than "never";
   2. a request built wrong — an element/region/resolution combination PRISM does not serve;
   3. a fault in the file tree or the mirror, including an FTP failure that fell back to a
      lagging mirror.

   (1) and (3) are closer to **transient** than permanent, and `GridUnavailable` is a
   `PermanentError`. (2) is permanent but is a caller bug, not a property of the data. "No grid
   for the requested date" describes a thing that does not happen.

   **What this reopens.** `IncompleteFetch` and the collect-gaps-across-a-range behaviour were
   built for gaps that do not exist. They are still useful — a range that runs up to today hits
   (1) at the end, and a caller does not want that to kill a 16,000-day fetch — but they were
   justified by the wrong reason, and "impute the missing days" is advice for a situation that
   does not arise.

   **Shapes to choose between**, none costed yet:

   - *Rename and reclassify.* Say what it is — the file was not served — and stop implying PRISM
     lacks the data. Whether it stays a `PermanentError` is the substantive part.
   - *Split it.* A not-yet-published date is a different thing from a bad request, and both are
     different from a tree fault. Three errors say three things; one says none of them.
   - *Disambiguate on failure.* On a `404`, ask `releaseDate` whether PRISM claims the grid, and
     raise `TransientError` if it does. Distinguishes (3) from (1) and (2) at the cost of one
     extra call on the failure path only.
   - *Leave it.* The behaviour is defensible; only the naming and the docs were wrong, and both
     are now corrected.

   Note that *consult metadata before downloading* — the shape originally proposed — is ruled
   out rather than merely unattractive: metadata is deliberately best-effort so an outage does
   not stop a grid downloading (design.md §7, an explicit reversal of an earlier abort choice).
   Treating "no record" as `GridUnavailable` would make a metadata outage look like PRISM has no
   grids at all.

   **Partly overtaken.** Capping a range at what PRISM has published, and stopping after a
   run of absences, landed separately — so the two behaviours that made the naming urgent
   are fixed. What remains is the name itself: `GridUnavailable` still says "no grid for
   the requested date" for a condition that is now only a request built wrong or a fault
   in the tree. Less pressing than it was, and still worth settling.

   Blocked on a decision, not on information.

A third build task, `tests/test_day_boundary.py`'s real assertions, waits on the decode modules and is
tracked in the build sequence (§11), not here.

## Deferred to a later release (post-0.1, in scope eventually)

Distinct from the non-goals (§8, out of scope on principle) and the still-to-do items above (which we
intend to finish for 0.1): these are features the library would take, deliberately held out of 0.1.
Each records *why* and *what it waits on*, so a deferral is never a bare mention.

| Feature | Why deferred | Waits on |
| --- | --- | --- |
| Unit conversion (°C→°F, opt-in) | keeps 0.1's "reads units, never infers" guarantee clean | a real user need; explicit, never a default, never in the §3 contract |
| Normals version selection (older vintages) | 0.1 serves the current 1991–2020 vintage; default stays newest | a probe of the mirror's `prior_versions/` (queued) |
| Solar time-series variables (`soltotal`, `solslope`) | 0.1 fetches solar only as normals (F8); these two exist as AN time-series grids incl. 4km (findings §5) but are unverified as a time-series product | mostly a **probe + docs update**: probe the solar time-series (which of the four variables, which resolutions, the date range, and whether `gridCount`/`releaseDate` cover them — if not, F4 needs a solar special-case), then fold the result into §2, add them to the time-series element set, and add units-map entries (the fetch/decode machinery is already variable-agnostic). Queued |
| Remote read (open a published destination read-only from a URI) | 0.1 fetches over FTP to a local directory; opening one from object storage is a separate read path | read-only remote `open()` via `fsspec`; the library still never *writes* to a remote store (§8). Reading a bare COG by byte-range from object storage is the one deferred item that touches the (now narrowed) no-partial-reads boundary (CLAUDE.md) |
| int16 grid storage | ~halves a multi-decade archive; irrelevant for a few days | a probe of PRISM's COG compression; opt-in only, never a default |
| Internal chunking / overviews | faster local clips if PRISM's COGs aren't internally tiled | a probe of the COG layout |
| Direct shapefile (`.shp`) reading | shapely, GeoJSON paths, and geopandas duck-typing already cover geometry input | `pyogrio` as an optional extra, only if asked |
| Async / concurrent fetching | sync matches the serial, paced fetch discipline; parallelism is deliberately discouraged | a real concurrency need — *not* resume, which is already in 0.1 (F2, §6) |
| Repair version metadata for already-stored grids | when the release-date/grid-count service is unavailable at fetch time, 0.1 stores the grid, warns loudly, and leaves the version fields (release date, grid count, provisional cutoff) absent. A re-run skips a grid that is already on disk, so it never backfills that metadata — unlike a *missing* grid, which resumable fetch does re-fetch (F2). Filling it in today means `fetch(replace=True)`, which needlessly re-downloads the grid | a manifest-only repair pass that re-queries the metadata service for stored grids whose version fields are absent and updates the manifest with no re-download — most of the query work already exists in `check_updates` |

Not on this list on purpose: **resumable fetches** are already in 0.1 (F2, §6 — a re-run skips what's
already stored and continues from the first missing date); the **FTP transport** is resolved (see
Decisions on record, above), not deferred; and the **API shape** is finalized in the design spec, not
held back.

---
