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
   `distribution-options.md`). The first release is now an archival one: the repository goes public
   and the release is archived on Zenodo for a DOI, with nothing uploaded to PyPI. The PyPI release
   comes later, with its own `publish.yml`, which does not exist yet. When it comes, it is a real,
   tested version, **not** a placeholder squat.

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

   - **Done 2026-09-08 — two elements built for the same dates no longer share a hash.**
     `build_dataarray` filled `content_sha256` with `f"{index:064d}"`, where the index counts
     dates. Element was not in it, so a `tmin` and a `tmax` built for the same dates came back
     byte-identical in that field, where a real fetch stores two different files and hashes
     each one.

     **Why it cost a consumer something.** The hash is not decoration; it is a field whose
     *disagreement* drives what `xarray` does. When two arrays disagree on a coordinate that is
     not an index, arithmetic drops it silently, and building a `Dataset` from them raises
     `MergeError` naming it. When they agree, neither happens. So the fixture was faithful in
     shape and unfaithful in the one field a consumer's handling turns on, and a downstream test
     written against it exercised neither path. It passed whether or not that consumer handled
     the case at all — the test that hides the bug it was written to catch. Found while designing
     `gddkit`'s labeled layer, which takes a `tmin` and a `tmax` and had to decide what happens to
     their provenance.

     **The fix this entry originally specified does not work, so it did not ship.** It said to hash
     the bytes the builder just made — the package's own `.tif` — so the value would differ by
     element and by date on its own. It does not. The synthetic raster is the same default array
     every time and neither the element nor the date reaches the file; they live only in the
     filename. Hashing the `.tif` alone returns one value for `tmin` and `tmax` *and* for every
     date, which is worse than what was there: dates differed before.

     What shipped hashes the filename together with the `.tif` bytes. That varies by element,
     date, region, resolution, and any `values=` passed — the same things that make a real fetch
     store two different files — and stays stable across runs, so a test can still pin a value.
     It gives up the claim that the fixture hashes exactly the quantity production hashes, which
     no consumer can check: a fixture hash never meets a real one. An explicit `content_sha256=`
     still pins one value on every date.

     The same change rewrote the docstring. It had said each date gets its own grid so the hash
     differs per date unless pinned — true, and silent about two elements, which is where it
     misled the reader.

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

5. **Done 2026-09-08 — the neutral `day_definition` is stamped alongside `prism_day_definition`.**
   Raised 2026-09-07 by the `gddkit` side, which reads either name.

   **Every real array went through the fallback, and that was measured rather than assumed.**
   `gddkit`'s `_labeled.py` accepts both names, and its own comment calls the fallback temporary —
   to be deleted once a release stamping the neutral name is the oldest one it supports. Running a
   real 4 km fetch through it on 7 September 2026 showed the input carrying
   `prism_day_definition: "24h ending 1200Z on the labeled date"` and no neutral name at all.

   **Why the neutral name matters to the consumer.** Reading only the prefixed name is
   source-specific code, which `gddkit`'s non-goals exclude permanently: it takes temperatures from
   anywhere, and a PRISM-shaped attribute name in its contract would make a second source a special
   case.

   **What shipped.** `to_dataarray` stamps both names from the one `DAY_DEFINITION` constant, so
   they cannot disagree. Both are in `CONTRACT_CORE`, so the decoder refuses to ship an array
   missing either, and both are in `_SHARED_ATTRS`, so a stacked cube keeps them as attributes and
   `to_dataset` lifts them to the `Dataset` — the pair travels the way the single name did.
   `prism_day_definition` is kept and is not deprecated. The reasoning is recorded in
   the data contract (`requirements.md` §3) and in `design.md`, where it supersedes the
   2026-09-02 note that said the names were being left alone.

   **What the consumer can do now, and not yet.** The fallback in `_labeled.py` can be deleted once
   the oldest `prism-climate` release `gddkit` supports is one that stamps both names — which is
   not true until this ships, so the branch stays for now.

6. **Done 2026-09-08 — the getting-started guide says a larger area costs disk, not download.**
   The guide already said each fetch "pulls a whole CONUS grid and crops it to your area as it
   lands". It never drew the consequence, which is the opposite of what a reader expects: the
   area is free.

   Measured on 7 September 2026, fetching at continental extent: 2.38 s and 1.77 MB per national
   grid, against 2.4 s per grid measured earlier for a nine-cell crop. Cropping saves disk and no
   time at all.

   That changes how a caller plans. Fetching one destination covering every location they might
   ever want costs the same downloads as one cell — only more disk — whereas discovering this late
   means re-downloading, because the area is fixed on the first fetch and a different area is a
   different destination. A consumer here spent 27 minutes fetching 150 days for nine cells, then
   needed six sites in four other states for the same dates and had to fetch them again.

   The guide now says it in "The mental model", next to the line the consequence follows from, and
   says to ask for the wider area up front if the disk is there.

7. **Done 2026-09-08 — the national grid can be kept without inventing a bounding box.** Companion to item 6:
   that one asks for the cost model to be documented, this one asks for the archive-building case
   to be a first-class call rather than a trick.

   **It is reachable today, but only by knowing something you should not have to.** `geometry` is
   required, so building a national archive means passing a box that covers the country — a caller
   has to look up roughly `(-125.1, 24.0, -66.4, 50.0)` and hope it is outside PRISM's extent on
   every side. Getting it slightly wrong silently trims the archive at an edge, and the failure
   surfaces later as a missing cell in some other analysis rather than as an error at fetch time.

   **And the clip still runs.** Every grid is passed through `crop_bbox` to a box that removes
   nothing. About 1.4 s of each grid's 2.4 s is local work — unzip, decode, crop, write, manifest —
   so a clip that cannot remove anything is measurable waste repeated once per grid, and an archive
   job is thousands of grids.

   **Done 2026-09-08 — `geometry=None` keeps the grid as PRISM serves it.** No box to look up, and
   nothing to get slightly wrong. `geometry` stays a required keyword, so `None` is a thing a caller
   says rather than one they drift into by forgetting the most consequential argument a fetch takes.

   It removes work rather than adding it: no clip to a box that cannot remove a cell, and no
   re-encode of a raster nothing has changed. Measured at 647 ms a grid stored against a national
   box and 441 ms as served, with identical bytes on disk — a third of the local work was the clip
   and the rewrite. On the 5,500 grids below, about 19 minutes. The stored `.tif` is now the file
   PRISM sent, so `content_sha256` describes the bytes on disk as well as the download, which it
   cannot do for a cropped destination.

   The other shape this entry offered — a named constant holding the national extent — was not
   taken. It still runs the clip, and it can still trim an edge if PRISM's extent ever differs from
   the number. Not clipping beats clipping to a figure we hope is right.

   Three things follow on the read side, each one a question with no answer when there is no extent:
   a read geometry is not checked against a stored extent, `mask=` without `geometry=` raises rather
   than returning an unmasked array, and `buffer=` at fetch is refused, since a margin around
   nothing would leave a caller believing they had widened something.

   **Why anyone wants this.** The archive, not the analysis. Downloads cost per date and not per
   area (item 6), so one national archive over a date range serves every location in it forever,
   while a cropped destination serves exactly the area chosen on the first fetch and nothing else.
   A consumer here has fetched roughly 5,500 national grids across several sessions and needed a
   different set of cells almost every time.

8. **Done 2026-09-08 — a large destination can be read a piece at a time.** The other half of item 7:
   that one asks for a way to *build* a national archive, this one is what happens when you then
   try to read one.

   `to_dataarray` calls `_load_element`, which decodes every stored grid for that element and
   stacks them. There is no public way to read one date, or a date range, or a point series,
   without that happening first — `extract_points` and `to_dataset` both go through it.

   **Measured 8 September 2026.** A destination holding 2,339 dates of two elements at continental
   extent is about 8 GB on disk. Reading nine cells out of it wants roughly **16 GB of memory**,
   because both elements are decoded and stacked before anything is selected. A consumer here
   needed thirty-four cells and had to reach for `Destination._decode_entry` — private — decoding
   one grid at a time and discarding it, which held memory flat at one grid and took 5.5 minutes.

   **The workaround is not one a consumer should be using**, which is the reason this is filed
   rather than shrugged at. Reaching into a private method is fine in a one-off extraction script
   and is not fine in library code or a test, so the capability effectively does not exist for
   anyone who cannot write throwaway code against internals.

   **Why it matters more once item 7 lands.** The point of a national archive is that it is large
   and long-lived and gets read many times for small pieces. A library that can write one but only
   read it whole makes the archive pattern it is being asked to support unusable at the size that
   makes it worth having.

   **Part done 2026-09-08 — a read no longer duplicates the destination in memory.** The 16 GB
   figure above had a cause nobody had looked for, and it was not the size of the data. Joining the
   stored grids held four full copies at the same moment: the list of decoded grids, a *deep* copy
   of each one (`DataArray.copy()` defaults to deep in xarray, which was not intended), the array
   `xr.concat` allocates, and one more from a final `sortby("time")` that reordered something
   already in order. Measured peak was **5.1x** the array handed back. One element of that 8 GB
   destination is about 4 GB of data, and five times 4 GB is what would not fit.

   The cube is now assembled into an array allocated once, one grid at a time, and each grid is
   dropped before the next is decoded. Measured peak: **1.1x** the result — the floor for anything
   that returns a real in-memory array. No API change, so every existing caller gets it without
   adopting anything, and reading *all* the dates is helped, which is the case a date filter can
   never help. Grids that cannot be preallocated together — different extents, from different
   `buffer` values in one destination — fall back to the old join and return the same cube.

   **Also done 2026-09-08 — a point series costs one grid, not the archive.** This is the piece the
   private `_decode_entry` workaround was standing in for, and it is now what the library does:
   `extract_points` decodes one stored grid, samples the cells, keeps the row of numbers, and drops
   the grid before opening the next. Sampling and joining commute, so the answer is the one a
   joined cube would have given, asserted outright rather than argued.

   Measured across 10, 20 and 40 dates, the peak moved 1.81 to 2.07 MB while the archive went 4.9
   to 19.6 MB — a constant rather than a share of the archive. The constant is a few times one grid
   because opening a stored grid holds the zip member's bytes, the masked read and the float32 cast
   at once, which is the decoder's cost and not the loop's.

   One thing had to be undone by hand and is worth knowing about anywhere else grids are walked in
   a loop: sampling reads the CRS through `rioxarray`'s `.rio` accessor, xarray caches that
   accessor on the array, and the two hold each other. A sampled grid therefore sits in a reference
   cycle that `del` does not break, waiting on the cyclic collector — which runs on counts of
   Python objects, and a grid barely moves that count because its pixels are one buffer. Left
   alone, the loop retained about twelve grids instead of one.

   **Done 2026-09-08, and that closes the item — a read can ask for part of a destination.**
   `dates=`/`start=`/`end=` on `to_dataarray`, `to_dataset` and `extract_points` filter the stored
   keys before any grid is opened, so reading a week out of five years costs a week. The date rules
   are the ones a fetch already uses, so a date is written the same way on both sides and the
   refusal to accept a list *and* a range comes from one place. Passing none of them reads the
   whole destination, which is what every existing caller does.

   `dates()` lists what a destination holds, as PRISM's own tokens, from the manifest.
   `release_info()` already carried them but is named for release metadata and returns five fields
   per grid where one list was wanted.

   **The open question is answered: a date the destination does not hold raises `DateNotStored`**,
   for a list and for a range alike. Returning the dates it has would hand back a wrong answer that
   looks like a right one, and a sum accumulated over 149 days when 150 were asked for is quietly
   short with nothing in the caller's code to show it. Asking for the intersection is now a line
   that says so, because `dates()` shipped alongside. Strict was also the reversible choice:
   loosening later breaks nobody, tightening later breaks everyone who came to rely on the silence.

9. **Fixed 2026-09-08 — a destination reads even if the metadata service was down for part of its range.**
   Found 2026-09-08 while writing the tests for item 8; not caused by that work, and older than it.

   A fetch that cannot reach PRISM's metadata service stores the grid and leaves the version fields
   absent — deliberate, warned about, and recorded in the requirements. A later fetch into the same
   destination while the service is up stores those fields. The destination then holds grids that
   disagree about which provenance fields they carry, and `to_dataarray` raises out of xarray's
   internals: `ValueError: coordinate 'prism_release_date' not present in all datasets`. The
   message names nothing a caller can act on, and there is no way to read the destination at all —
   not even the dates that are fine.

   **Fixed 2026-09-08 — a field that is not on every grid is left off the cube, with a warning.**
   That is the contract's own rule one level up: these three fields may be absent, so where the cube
   cannot say one for every date it does not claim it for any. The warning is a `ProvenanceWarning`
   naming the dates that lack the field and pointing at `release_info`, which still reports the
   stored value per grid — so nothing is lost, it is only not on the array, and a consumer's
   existing handling for "this field is absent" is the handling for this too.

   The dropped field comes off the attributes as well as the coordinates. Leaving it in the
   attributes would be worse than the error it replaced: the cube would carry one grid's release
   date as a single value describing every date, which is the collision that promoting these fields
   to a `time` coordinate exists to prevent.

   Two alternatives, both rejected. Filling the gaps with `None` invents a per-date "unknown" the
   contract does not have, and turns `prism_grid_count` from an integer coordinate into an object
   one. Refusing with a better message keeps the strictness but leaves a caller holding a
   destination whose temperature data is fine and unreadable because a release date is missing.

   **What this does not do is put the metadata back.** That is the deferred "repair version metadata
   for already-stored grids" below — a manifest-only pass that re-queries the service for stored
   grids whose version fields are absent, with no re-download. Until it exists, `replace=True` on
   those dates is the way to get the field back onto the array, and the warning says so.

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
| Async / concurrent fetching | sync matches the serial, paced fetch discipline; parallelism is deliberately discouraged | a real concurrency need — *not* resume, which is already in 0.1 (F2, §6). **One has now appeared, with measurements — see the note below this table.** |
| Repair version metadata for already-stored grids | when the release-date/grid-count service is unavailable at fetch time, 0.1 stores the grid, warns loudly, and leaves the version fields (release date, grid count, provisional cutoff) absent. A re-run skips a grid that is already on disk, so it never backfills that metadata — unlike a *missing* grid, which resumable fetch does re-fetch (F2). Filling it in today means `fetch(replace=True)`, which needlessly re-downloads the grid | a manifest-only repair pass that re-queries the metadata service for stored grids whose version fields are absent and updates the manifest with no re-download — most of the query work already exists in `check_updates` |

### The concurrency deferral now has the need it was waiting on

Recorded 2026-09-07 by the `gddkit` side, which fetched about 2,500 daily grids in a day and will
need roughly 3,000 more. **The evidence, not a request** — the deferral says it waits on a real
need, and this is what one looks like.

**The link is not the constraint, and neither is bandwidth.** Timed over 320 dates at continental
extent, one date (two elements) takes 4.8 s, so **2.38 s per national grid**. A raw `curl` of one
PRISM file, run *concurrently with the fetch*, completed in **1.05 s at 2.4 MB/s** — full speed,
which means the fetch was nowhere near saturating anything. Effective throughput through the
library is **0.76 MB/s**.

So roughly **1 second of each grid is network and 1.4 seconds is local work** — unzip, decode the
BIL, crop, write, update the manifest. The two costs are near-equal and overlap perfectly: while
one grid is being decoded, the next could be downloading. Two to four concurrent fetches should
approach a 2–4× speedup, which turns a four-hour archive job into something over an hour.

Switching a machine from wifi to wired ethernet mid-fetch changed the median from 4.82 s to 5.04 s
per date — noise, and confirmation that the local link was never the bottleneck.

**Two constraints on whatever is built.** It belongs here rather than in a consumer working around
the API. And PRISM is a public service run by a university: a handful of concurrent connections is
neighbourly, dozens is not, so the default should be conservative and the ceiling documented.

Not on this list on purpose: **resumable fetches** are already in 0.1 (F2, §6 — a re-run skips what's
already stored and continues from the first missing date); the **FTP transport** is resolved (see
Decisions on record, above), not deferred; and the **API shape** is finalized in the design spec, not
held back.

---
