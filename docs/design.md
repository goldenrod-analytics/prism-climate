# prism-climate — Design

**Status:** OUTLINE for review. This is a skeleton — each section states what it will cover, not the
content yet. Once the structure is agreed, it gets filled in.

**What this document is.** `requirements.md` says *what* the library must do and why. This says
*how* the code is organized and works — module boundaries, function signatures, internals, and the
testing approach. Where the two disagree, that is a bug to fix, not a difference to live with.

**Two inputs still pending from Tim** (carried as flags, not blockers — the same way requirements.md
carries them):
- the output shape `(time, y, x)` — load-bearing for the normalize step and the public API;
- the cache format (a directory of zips, extracted files + JSON, or a SQLite index) — internal to the
  cache module only.
Everything else is pinned by the requirements and the probe findings, so the rest of the design can
be written now.

---

## 1. Architecture at a glance
- The one split that matters: a **network-and-cache layer** (talks to PRISM, stores bytes) kept
  separate from a **pure transform layer** (bytes → `xarray`, no network). Why: the transform layer
  is then testable against hand-built fixture packages, with no live service.
- The module map (from requirements §10) and a one-figure data flow: a request → fetch (or cache
  hit) → unpack → normalize → optional subset → a contract-shaped `DataArray`.
- Where the two package halves meet: this library produces; `gddkit` consumes; they touch only
  through the data contract.

## 2. Module-by-module design
For each: its job, its public functions with signatures and types, what it does *not* do, and how it
is tested. Pure-logic modules first (easiest to pin), then the network ones.

- **`_endpoints.py`** — build every URL as pure string work: time-series data, `releaseDate`,
  `gridCount`, and the normals FTP/HTTPS mirror. No network. (Everything here is fully determined by
  the probes.)
- **`_package.py`** — unzip a grid package; parse `.info.txt` (the compound `PRISM_DATASET_TYPE`,
  stored verbatim) and `.stn.csv`; pull out the COG; keep the ancillary files as provenance. Handles
  the normals-package differences (no version fields; `.stn.csv` only on the monthly normal). Raises
  on a malformed package.
- **`_normalize.py`** — COG → `DataArray`: attach CRS and coordinates, turn PRISM's `-9999` into
  `NaN`, set `units` per element, and stamp every provenance attribute. **Output shape pending Tim.**
  Covers the normals provenance variant (period + vintage in place of release date + grid count).
- **`_subset.py`** — local only, after the full grid is on disk: bounding-box clip, polygon mask
  (cells outside → `NaN`), and nearest-cell point extraction to a `(time,)` series. Output stays
  contract-shaped and keeps the CRS. A `bbox` passed to a fetch is a **crop-on-read convenience** —
  server-side subsetting is foreclosed, so the full CONUS grid is still what gets fetched and cached,
  and the crop happens locally on read.
- **`_fetch.py`** — the HTTP client under the fetch discipline: pace at ≥2 s, identify in the
  `User-Agent`, detect a rate-limit refusal by its payload (HTTP 200 with an `_error_msg` filename)
  and never retry into it, remember a refusal for the Pacific day, back off only on 5xx/timeout, and
  resume an interrupted range. Separately, the static normals-mirror fetch (no twice-per-day limit).
- **`_cache.py`** — persist full-region grids, keyed on `(element, region, resolution, date,
  dataset_type)`; store the content hash, release date, and grid count alongside; decide staleness
  from the `releaseDate` service, never by re-downloading; a hit never touches the network. **Cache
  format pending Tim.**
- **`__init__.py`** — the public surface (building on the API sketch in requirements §7). **Fetching
  splits by arity, each function with a single return type:** `get_grid(element: str, …) -> DataArray`
  (the single-variable atom — the gddkit contract type, with units and provenance on the object
  itself) and `get_grids(elements: Sequence[str], …) -> Dataset` (a multi-variable collection;
  because all PRISM variables for one date/region/resolution share the exact grid, the assembly is
  lossless). The same one-vs-many split extends to the date-range fetch (naming TBD). Plus
  `get_normals`, `clip`, `extract_point`, `release_info`, `provisional_boundary`, `set_cache`.
  Variables are **required** — no tmin/tmax default; that assumption belongs in a consumer, not the
  general-purpose library. Still-open API choices are in §7.

## 3. The data contract, in code
- How each provenance attribute is produced and attached, and the per-element units map.
- The normals variant of the attributes, and why the version-service attributes are absent there.
- How provenance survives a subset (a clip or a point extraction carries the same attributes through).

## 4. Version awareness and staleness
- How provisional-vs-stable is decided from the grid count, and how `provisional_boundary` finds the
  cutoff date with one `releaseDate` walk.
- How a cached grid's staleness is checked against the live release date without downloading it.
- Why none of this applies to normals (static within a vintage; the library records the vintage, it
  does not poll).

## 5. Error handling
- The typed error taxonomy (out-of-range date, no grid for the date, unrecognized
  element/region/resolution, rate-limit refusal, malformed package), each naming what was requested.
  Includes a distinct **terminal "unavailable after retries"** error, so a caller can decide how to
  handle a gap — gap tolerance and imputation are the caller's concern, not the library's — and the
  library never returns an empty grid in its place.
- Transient vs. permanent, so a caller knows whether a backed-off retry is even sensible.
- The rule the whole library rests on: fail loudly, never return an empty or all-`NaN` grid in place
  of data it could not fetch.

## 6. Testing strategy
- The split: pure-logic unit tests (endpoints, package parsing, normalize, subset) vs. cache-behavior
  tests (a hit never hits the network; staleness logic) vs. the day-boundary format check.
- **The synthetic fixture builder** — how we hand-build a tiny grid package (a small `.tif` plus a
  real `.info.txt` and `.stn.csv`, zipped) so the transform layer is tested with no live service and
  no committed PRISM grid. Both time-series and normals shapes.
- What runs in CI (everything here — offline), and what stays a probe (anything needing the live
  service). Fixtures cover **both resolutions** (4km and 800m differ in size, and 800m is the native
  model output while 4km is upscaled) and **more than one variable** (units differ), so the tests
  exercise the real shape rather than a single case.
- How this feeds the per-feature **test-list gate**: this section is the plan and the fixtures; the
  detailed test list for each module is still a conversation held when we build that module.

## 7. Design decisions

**Resolved (2026-08-27):**
- **Single vs multiple variables.** One variable returns a `DataArray`, several return a `Dataset`,
  via **two named functions** (`get_grid` / `get_grids`) rather than one overloaded function. General
  rationale: a single-variable grid is PRISM's atomic product (one variable per request and package),
  so the `DataArray` is the natural atom and the `gddkit` contract type, carrying its own units and
  provenance; fetching several variables at once is a common need, and since all PRISM variables for
  one date/region/resolution share the exact grid, a `Dataset` assembles them losslessly; and two
  functions, each with a single return type, read more clearly than one function whose return type
  depends on its argument. Two consequences the design must honour: **(a)** units and per-variable
  provenance (element, release date, grid count, dataset type, hash) live on each member `DataArray`;
  only the shared facts (region, resolution, date, day definition, package version, fetch time) go on
  the `Dataset`. **(b)** A multi-variable fetch is several downloads — cache each as it succeeds and
  raise naming any that fail; **never** return a partial `Dataset`. Variables are required (no
  default): defaulting to particular variables would bake a use-case assumption into a
  general-purpose library.

**Still open:**
- **Cache format** — Tim's call (§5 flag).
- **Output shape** — Tim's call (§2 flag); the proposed `(time, y, x)` is very likely, so most code
  can assume it with low rework risk.
- **API shape (remaining)** — a `Client` object vs. module-level functions; how the cache and pacing
  are configured (argument / env var / config file); sync-only now vs. an opt-in async variant later.
- Pinned regression values and how a numerics change is gated (per the versioning policy).

## 8. Build order
- The inside-out sequence from requirements §11: endpoints → fetch + cache → package → normalize →
  subset, with the cheap version-signal logic early, and the day-boundary format check once the
  decode path exists. Each module lands with its tests, behind the test-list gate.
