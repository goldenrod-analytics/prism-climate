# To do

Work that is outstanding, and work deliberately held back. Split out of `requirements.md` §9,
which keeps only the decisions already taken — a requirements document says what the library
must do, and a list of what is not done yet ages on a different clock.

Three kinds of item, and the difference matters:

- **Before 1.0** — work owed before the interface is frozen.
- **Open questions** — the information exists; somebody has to choose.
- **Deferred** — features the library would take, deliberately held out of 0.1. Each records why
  and what it waits on, so a deferral is never a bare mention.

Nothing here is a non-goal. Those are `requirements.md` §8, and they are out of scope on
principle rather than on timing.

---

## Before 1.0

1. **Harden `prism_climate.testing` before 1.0.** The fixture builders were published in a
   deliberately half-finished state, so downstream integration work could stop faking at its own
   seam. What was done now is the part that is expensive later: the parameter names and the
   return type, because changing those after people import them costs a release and a changelog
   entry. What was left, because adding it later breaks nobody:

   - **Input validation.** Pass a 1-D array, or a date as `"2025-05-01"` where a token is
     wanted, and you currently get a traceback out of `rasterio` rather than a message naming
     what you did wrong. This is a real cost, accepted to publish the builders early, not an oversight.
   - **Docstrings written for a stranger** — someone who has never seen PRISM's package layout,
     rather than someone who already knows what a `.stn.csv` is.
   - **Tests of the builders themselves.** They are currently exercised only through the tests
     that happen to use them, plus a handful of direct checks; each parameter is not pinned.

---

## Open questions

1. **Should a request that is systematically wrong raise its own error type?** `GridUnavailable`
   means the file tree would not serve a grid: a request built wrong, or a fault in the tree or
   mirror (PRISM's record has no gaps, findings §7). It stays a `PermanentError`.

   The systematic case — five consecutive absences — raises a plain `GridUnavailable` with a
   distinguishing message. "Your request is wrong" and "one date was not served" are different
   failures a caller might handle differently, and telling them apart currently means matching on
   the message. A distinct type would fix that. Not built: it is error granularity rather than
   naming, and nobody has asked for it.

---

## Deferred to a later release (post-0.1, in scope eventually)

Distinct from the non-goals (§8, out of scope on principle): these are features the library would take, deliberately held out of 0.1.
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

Recorded 2026-09-07, from fetching a multi-year national archive of daily grids. **The evidence,
not a request** — the deferral says it waits on a real need, and this is what one looks like.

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
already stored and continues from the first missing date); the **FTP transport** is resolved (requirements §9,
"Decisions on record"), not deferred; and the **API shape** is finalized in the design spec, not
held back.

---
