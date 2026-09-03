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

   One more, and it is not like the other three. Those are things left out, which a later
   release can add without breaking anyone. This one is present and wrong, and it weakens
   the tests of anybody who trusts it:

   - **Two elements built for the same dates get the same content hash.**
     `build_dataarray` fills the hash with `f"{index:064d}"`, where the index counts dates.
     Element is not in it, so a `tmin` and a `tmax` built for the same dates come back
     byte-identical in that field. A real fetch stores two different files and hashes each
     one, so the two always differ.

     **Why this one costs a consumer something.** The hash is not decoration; it is a field
     whose *disagreement* drives what `xarray` does. When two arrays disagree on a
     coordinate that is not an index, arithmetic drops it silently, and building a
     `Dataset` from them raises `MergeError` naming it. When they agree, neither happens.
     So the fixture is faithful in shape and unfaithful in the one field a consumer's
     handling turns on, and a downstream test written against it exercises neither path.
     It passes whether or not that consumer handles the case at all — the test that hides
     the bug it was written to catch.

     Found while designing `gddkit`'s labeled layer, which takes a `tmin` and a `tmax` and
     had to decide what happens to their provenance. Measured on real builder output: with
     the hashes as they come, averaging the two keeps every coordinate; with the hashes set
     apart by hand, the coordinate disappears without a warning.

     **The shape of a fix**, for whoever picks it up. Hash the bytes the builder just made
     rather than counting dates — the package's own `.tif` is right there, and hashing it
     mirrors what the library does in production, so the value differs by element and by
     date on its own and cannot drift from reality again. An explicit `content_sha256=`
     argument keeps pinning a value for a test that needs one.

     **Nothing currently depends on the value.** The only reference to the counting form is
     the line that writes it; every test in this repository passes its own hash explicitly.
     So the change is small, and the only other thing it touches is a docstring.

     The docstring is worth a look at the same time. It says each date gets its own grid so
     the hash differs per date unless pinned, which is true, and says nothing about two
     elements — which is where the reader is misled.

A third build task, `tests/test_day_boundary.py`'s real assertions, waits on the decode modules and is
tracked in the build sequence (§11), not here.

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
