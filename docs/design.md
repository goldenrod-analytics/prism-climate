# prism-climate — Design

**Status:** Draft for review. Signatures are provisional and marked where a pending decision would
move them.

**What this document is.** `requirements.md` says *what* the library must do and why. This says
*how* the code is organized and works — module boundaries, function signatures, internals, and the
testing approach. Where the two disagree, that is a bug to fix, not a difference to live with.

**Two inputs still pending from Tim** (carried as flags, not blockers — the same way requirements.md
carries them):
- the output shape `(time, y, x)` — load-bearing for the normalize step and the public API;
- the cache format (a directory of zips, extracted files + JSON, or a SQLite index) — internal to the
  cache module, hidden behind the backend interface in §2.

Everything else is pinned by the requirements and the probe findings, so the rest of the design is
written now.

---

## 1. Architecture at a glance

One split organizes the whole library: a **network-and-cache layer** that talks to PRISM and stores
bytes, kept apart from a **pure transform layer** that turns bytes into `xarray` objects with no
network. The transform layer takes and returns arrays and dictionaries only, so it is tested against
hand-built fixture packages with no live service — which is most of the library's logic.

```
 get_grid / get_grids / get_date_range / get_normals   ← public API (__init__)
        │
        ▼
   _cache.get(key) ──hit──▶ decode path below (no network)
        │ miss
        ▼
   _fetch.fetch(url)  ◀── _endpoints builds the url      [network layer]
        │  bytes (a .zip grid package)
        ▼
   _cache.put(key, bytes)                                 ────────────────
        │
        ▼
   _package: unzip → parse .info.txt / .stn.csv → COG    [pure transform]
        │
        ▼
   _normalize: COG → DataArray (CRS, NaN, units, provenance attrs)
        │
        ▼
   _subset (optional): bbox clip / polygon mask / point  → DataArray | (time,)
        │
        ▼
   one variable → DataArray ;  several → assembled into a Dataset
```

The two package halves meet only at the data contract (§3): this library produces contract-shaped
`xarray` objects; the consuming package reads them. The two never import each other.

**Module map** (private, underscore-prefixed; the layout is fixed in requirements §10):

| Module | Layer | Job |
| --- | --- | --- |
| `_endpoints` | pure | build every URL |
| `_fetch` | network | HTTP under the fetch discipline |
| `_cache` | network-adjacent | persist full grids; decide staleness without re-downloading |
| `_package` | pure | unzip and parse a grid package |
| `_normalize` | pure | package → `DataArray` with provenance |
| `_subset` | pure | local bbox / polygon / point |
| `__init__` | public | the API surface |

---

## 2. Module-by-module design

For each module: its job, its key signatures, what it returns, what it deliberately does not do, and
how it is tested. Pure-logic modules first (easiest to pin), then the network ones.

### `_endpoints.py` — URL construction (pure)

Builds every URL as string work, with no network. It is the one place that knows PRISM's path shapes
and the resolution-token quirk (the request path uses `4km`/`800m`; filenames use `25m`/`30s`).

```python
def data_url(element: str, date: str, res: str = "4km", region: str = "us") -> str: ...
def releasedate_url(element: str, date: str, res: str = "4km", region: str = "us",
                    *, date2: str | None = None, as_json: bool = False) -> str: ...
def gridcount_url(element: str, date: str, region: str = "us") -> str: ...  # no res segment
def normals_url(element: str, period: str, timestep: str,
                res: str = "4km", region: str = "us") -> str: ...           # FTP/HTTPS mirror
```

- `date` is `YYYYMMDD` / `YYYYMM` / `YYYY` for the time series; the normals `period` uses the 2020
  placeholder year (`20200501` / `202005` / `2020`) and `timestep` is `daily` or `monthly`.
- **Validation belongs here:** an unrecognized element, region, or resolution raises rather than
  building a doomed URL (the never-default rule). Date-range and timestep validity are checked too.
- **Returns:** a URL string.
- **Does not:** touch the network; know anything about caching or decoding.
- **Tested:** pure string assertions — every documented example URL, and the cases that should raise
  an error (an unknown element, region, or resolution).

### `_package.py` — unzip and parse (pure)

Turns the downloaded `.zip` bytes into a parsed, in-memory object. It leaves the COG bytes encoded;
turning them into an array is `_normalize`'s job (below).

```python
@dataclass(frozen=True)
class GridPackage:
    tif: bytes                       # the COG raster, still encoded
    info: dict[str, str]             # .info.txt KEY: value lines, values verbatim
    stations: list[StationRow] | None  # .stn.csv rows, or None when absent (daily/annual normals)
    fgdc_xml: str                    # .xml — carries units and the normals period
    filename: str                    # the package filename (resolution token, date token)
    ancillary: dict[str, bytes]      # .prj, .stx, .tif.aux.xml, kept as provenance

def parse_package(zip_bytes: bytes, *, filename: str) -> GridPackage: ...
```

- Reads `PRISM_DATASET_TYPE` **verbatim** (it is a compound token — `an91/r2112`, or for normals
  `an91/r2207h, normals/9120.b`; solar normals carry no `normals` segment, so the token is not used
  to *detect* a normal — the `_avg_30y` filename and the `/normals/` path are).
- Handles the normals differences: no version fields; `.stn.csv` present only on the monthly normal.
- A package missing its `.tif` or its expected ancillary files raises `MalformedPackage` (§5).
- **Returns:** a `GridPackage` (the dataclass above) — the raw COG bytes plus the parsed metadata.
- **Does not:** open the raster, hit the network, or apply units/CRS.
- **Tested:** against synthetic fixture packages (a hand-built zip), for both the time-series and
  normals shapes.

### `_normalize.py` — package → `DataArray` (pure)

Decodes the COG and attaches everything the contract requires. This is where the output shape and the
provenance attributes are set.

```python
def to_dataarray(pkg: GridPackage, *, fetch_datetime: datetime,
                 release_date: str | None, grid_count: int | None) -> xr.DataArray: ...
def stack_time(grids: Sequence[xr.DataArray]) -> xr.DataArray: ...     # a range → (time, y, x)
def to_dataset(grids: Sequence[xr.DataArray]) -> xr.Dataset: ...       # several variables → Dataset
```

- Opens the COG with `rioxarray`, so CRS, coordinates, and the nodata value all come from the raster
  itself; the nodata cells become `NaN` (PRISM's COGs declare their nodata as `-9999` — verified on
  every probed grid, probes/findings.md §0 and requirements §3 — but the library reads it from the
  raster rather than hardcoding it). Then it sets `units` from the per-element units map (if the element isn't in the
  map, it raises an error instead of guessing a unit).
- Stamps the provenance attributes — for a time-series grid: `units`, `prism_element`, `prism_region`,
  `prism_resolution`, `prism_release_date`, `prism_grid_count`, `prism_dataset_type`,
  `prism_day_definition`, `fetch_datetime`, `content_sha256`, `prism_climate_version` (the §3 table is
  the authoritative list of each and where it comes from). Normals get the `prism_normals_period` /
  `prism_normals_version` variant, with the period read from the FGDC `.xml` rather than a `.info.txt`
  field.
- **Output shape `(time, y, x)` — pending Tim.** A single grid is `time`-length 1; `stack_time`
  concatenates a range along `time`; `to_dataset` combines variables, putting shared attributes on
  the `Dataset` and per-variable attributes (units, element, release date, grid count, dataset type,
  hash) on each member (§3, §7).
- **Returns:** an `xarray.DataArray` for one grid; `to_dataset` returns an `xarray.Dataset`.
- **Does not:** compute anything (no GDD, no aggregation), subset, or fetch.
- **Tested:** contract checks — dims, `units`, `NaN` handling, every provenance attribute — against
  fixtures, at both resolutions and for more than one variable.

### `_subset.py` — local spatial operations (pure)

Runs only after a full grid is on disk; never changes what the cache holds.

```python
def clip_bbox(da: xr.DataArray, bbox: tuple[float, float, float, float]) -> xr.DataArray: ...
def mask_geometry(da: xr.DataArray, geometry: BaseGeometry) -> xr.DataArray: ...   # outside → NaN
def extract_point(da: xr.DataArray, lon: float, lat: float) -> xr.DataArray: ...   # → (time,)
```

- `clip_bbox` clips to a rectangle; `mask_geometry` takes an arbitrary polygon and sets every cell
  outside the polygon to `NaN`, so the result follows the polygon's own boundary, not its bounding
  box (both use `rioxarray`/`shapely`). A point extraction returns the **nearest cell** — the single
  grid cell the point falls in — with no interpolation. Output stays contract-shaped and keeps the
  CRS and the provenance attributes.
- When you pass a bounding box to a fetch, the library still downloads and caches the whole CONUS
  grid (server-side subsetting is foreclosed), then crops it locally as it returns the result.
- **Returns:** a contract-shaped `DataArray` (a `(time,)` series from `extract_point`).
- **Does not:** aggregate (zonal statistics are the caller's job), interpolate, or reproject beyond
  exposing the CRS.
- **Tested:** a small known grid, asserting the bbox clip window; the polygon mask using an
  **irregular polygon (a real geojson), not a rectangle**, so cells outside it come back `NaN`; and
  that `extract_point` returns the value of the nearest cell, never an interpolation between
  neighbours.

### `_fetch.py` — HTTP under the fetch discipline (network)

The only module that makes network calls for grids. Every rule in requirements §6 lives here.

```python
def fetch(url: str, *, timeout: float = 120.0) -> Fetched: ...            # a grid package
def fetch_metadata(url: str, *, timeout: float = 60.0) -> str: ...        # releaseDate / gridCount
def fetch_normals(url: str, *, timeout: float = 120.0) -> Fetched: ...    # the normals mirror
```

- **Pace** at ≥ 2 s between requests (configurable up, never down); identify in the `User-Agent`;
  **serial** by default (any parallelism is opt-in, capped, loud).
- **Detect a rate-limit refusal by its payload**, not its status: an HTTP 200 whose
  `Content-Disposition` filename ends `_error_msg_<N>.txt` instead of `.zip` raises a distinct,
  **non-retryable** `RateLimitRejection`. Back off (exponential) only on 5xx and timeouts; **never**
  retry into a refusal.
- **Remember a refusal.** A refused grid is recorded with its Pacific date (via the cache, below) and
  short-circuited until the next Pacific midnight, so an independent later request for the same grid
  does not re-offend.
- The **normals mirror** is a static file server: `fetch_normals` reads the filename from the URL and
  is not subject to the twice-per-day limit, but is still paced and identified.
- **Resumable range:** a range fetch is a loop over dates, and each date checks the cache first — so
  after an interruption the dates already fetched are cache hits and get skipped, and the loop resumes
  at the first missing date. The cache is the progress marker; nothing separate records it.
- **Returns:** a `Fetched` (the raw bytes, the filename, and the status) for a grid; `fetch_metadata`
  returns the response text.
- **Does not:** decode, cache-decide freshness, or parallelize by default.
- **Tested:** the tests swap the real network call for a stand-in that returns prepared responses, so
  they run offline — checking throttle timing, refusal detection, backoff on 5xx, the refusal
  short-circuit, and that an interrupted range fetch, re-run, downloads only the dates still missing.
  Never against the live service.

### `_cache.py` — persist grids; decide staleness without re-downloading (network-adjacent)

The primary interface and a correctness concern, not a performance one: a miss that should have been
a hit costs the ability to fetch that grid for the rest of the day, and which vintage the cache
serves changes a user's numbers.

```python
CacheKey = tuple[str, str, str, str, str]   # (element, region, resolution, date, dataset_type)

class CacheBackend(Protocol):               # the format decision hides behind this
    def get(self, key: CacheKey) -> CachedGrid | None: ...
    def put(self, key: CacheKey, grid: CachedGrid) -> None: ...
    def record_refusal(self, key: CacheKey, pacific_day: date) -> None: ...
    def is_refused(self, key: CacheKey, pacific_day: date) -> bool: ...

@dataclass
class CachedGrid:
    package: bytes                  # the full-region grid, exactly as downloaded
    content_sha256: str
    release_date: str | None
    grid_count: int | None
```

- **Full-region grids only** — spatial subsets are computed on read and never stored, which is why
  the key carries no spatial component.
- **Freshness is decided by the `releaseDate` service, never by re-downloading:** compare a cached
  grid's stored release date against the live one; a grid that meets the stable definition (grid
  count maxed, older than the boundary, release date settled) is never re-fetched. A cache **hit
  never touches the network**; a version check may.
- **`is_provisional`** is a queryable property so a user can ask which cached grids may still move.
- Refusal markers live here (the cache directory is their natural home) and expire on their own at
  the Pacific-day boundary.
- **Cache format — pending Tim.** The `CacheBackend` interface is stable; the leaning choice (a
  SQLite index over a blob directory) is one implementation of it, and a directory-of-zips backend is
  another. Nothing above this interface changes with the decision.
- **Returns:** `CacheBackend.get` returns a `CachedGrid` on a hit, or `None` on a miss.
- **Tested:** a cache hit returns with no network call (the test asserts the network stand-in was
  never touched); the staleness check re-fetches only when a stubbed `releaseDate` has advanced; and a
  grid stored then reloaded comes back identical.

### `__init__.py` — the public surface

Building on the API sketch in requirements §7. Fetching splits by arity, each function with a single
return type (§7):

```python
def get_grid(element: str, date: str, *, res="4km", region="us",
             bbox=None) -> xr.DataArray: ...
def get_grids(elements: Sequence[str], date: str, *, res="4km", region="us",
              bbox=None) -> xr.Dataset: ...
def get_date_range(element: str, start: str, end: str, *, res="4km", region="us",
                   bbox=None) -> xr.DataArray: ...                  # (time, y, x)
def get_normals(element: str, timestep: str, period: str, *, res="800m",
                region="us") -> xr.DataArray: ...
def clip(obj, *, bbox=None, geometry=None): ...
def extract_point(obj, *, lon: float, lat: float): ...
def release_info(element, start, end, *, res="4km", region="us"): ...
def provisional_boundary(element, *, res="4km", region="us") -> str: ...
def set_cache(path: str) -> None: ...
```

- The three fetch functions vary on different axes: **`get_grid`** is one variable for one date;
  **`get_grids`** is several variables for one date, returned as a `Dataset`; **`get_date_range`** is
  one variable across a date range, stacked into a `(time, y, x)` cube — a *time series of grids*, not
  tabular data. A multi-variable range fetch follows the same one-vs-many rule (naming TBD).
- Variables are **required** — no default set, since a default would bake a use-case assumption into a
  general-purpose library.
- **Still-open API choices (§7):** a `Client(cache=…, min_interval=…, user_agent=…)` object vs. these
  module-level functions; how the cache and pacing are configured; sync-only now vs. an opt-in async
  variant later.

---

## 3. The data contract, in code

The contract (requirements §3) is the whole interface to the consuming package; it must be produced
identically every time. Each output is an `xarray.DataArray` with dims `(time, y, x)` (or `(time,)`
for a point), `NaN` for missing, coordinates carrying the CRS, and the provenance attributes below.

**Where each provenance value comes from:**

| attr | source |
| --- | --- |
| `units` | the per-element units map in `_normalize` (never inferred) |
| `prism_element`, `prism_region`, `prism_resolution` | the request |
| `prism_release_date` | the `releaseDate` service (stored in the cache) |
| `prism_grid_count` | the `gridCount` service (not the package field) |
| `prism_dataset_type` | `PRISM_DATASET_TYPE` from `.info.txt`, verbatim |
| `prism_day_definition` | the constant `"24h ending 1200Z on the labeled date"` |
| `fetch_datetime` | set by `_fetch` at retrieval |
| `content_sha256` | hash of the `.tif` bytes |
| `prism_climate_version` | the package version |

**Units map** (requirements §2): `ppt` → `mm`; `tmin`/`tmax`/`tmean`/`tdmean` → `degC`; `vpdmin`/
`vpdmax` → `hPa`; the solar normals → `MJ m-2 day-1`, and `soltrans` → dimensionless. An element not
in the map raises.

**Normals variant:** drop `prism_release_date` and `prism_grid_count`; add `prism_normals_period`
(from the `.xml`) and `prism_normals_version` (from `PRISM_DATASET_VERSION`). `prism_dataset_type`
stays the verbatim compound token.

**`Dataset` attribute placement** (§7): because units and provenance differ per variable, they live
on each member `DataArray`; only the facts shared by every variable in the set — region, resolution,
date, day definition, package version, fetch time — go on the `Dataset`.

**Provenance survives a subset.** `clip`, `mask`, and `extract_point` carry the attributes through
unchanged; the transform functions copy attributes explicitly rather than relying on xarray's
attribute handling, which drops them under many operations.

---

## 4. Version awareness and staleness

- **`provisional_boundary`** returns the newest data date currently at the maximum grid count — one
  `releaseDate` range walk finds it. Anything after it is provisional. The boundary is a queried date,
  not a hardcoded window.
- **`release_info`** returns, per date, the release date, the grid count (1–8), and a `provisional`
  flag, all from one `releaseDate` range call — so a consumer decides when to re-fetch without
  downloading a grid.
- **Cache staleness** compares a cached grid's stored release date against the live one; if it has
  advanced (a re-model, or a bulk reprocess of an already-stable grid), the grid is re-fetched. The
  grid count classifies provisional vs. stable; the release date detects a re-release.
- **Normals do not participate.** They carry no grid count and no release date, so there is nothing
  to poll; a cached normal is used as-is, and its recorded version is how a later vintage is noticed.

---

## 5. Error handling

Every failure raises a clear, typed error that names what was requested; the library never returns an
empty grid, a placeholder, or an all-`NaN` array in place of data it could not fetch.

```
PrismClimateError
├── TransientError            # worth a backed-off retry
│   └── (5xx / timeout wrappers)
└── PermanentError            # do not retry
    ├── DateOutOfRange        # daily < 1981, or monthly/annual < 1895
    ├── GridUnavailable       # no grid for the date, or absent after retries — the terminal case
    ├── UnknownElement / UnknownRegion / UnknownResolution
    ├── RateLimitRejection    # HTTP 200 with an _error_msg filename; non-retryable
    └── MalformedPackage      # missing .tif or ancillary files
```

- The transient/permanent split tells a caller whether a retry is even sensible.
- `GridUnavailable` is the distinct **terminal "unavailable after retries"** error, so a caller can
  decide how to handle a gap — gap tolerance and imputation are the caller's concern, not the
  library's — and the library never returns an empty grid in its place.
- `RateLimitRejection` is detected by the payload, not the status, and is never retried.

---

## 6. Testing strategy

- **The split.** Pure-logic unit tests (`_endpoints`, `_package`, `_normalize`, `_subset`) need no
  network. Cache-behavior tests assert a hit never hits the network and that staleness logic is
  correct against a stubbed `releaseDate`. The day-boundary test is a format check that a decoded grid
  stamps `prism_day_definition` and keeps PRISM's own date label.
- **The synthetic fixture builder.** A helper hand-builds a tiny but valid grid package — a small
  `.tif` plus a real `.info.txt`, `.stn.csv`, and `.xml`, zipped — so the transform layer is tested
  with no live service and no committed PRISM grid. It builds both the time-series and normals shapes.
- Fixtures cover **both resolutions** (4km and 800m differ in size, and 800m is the native model
  output while 4km is upscaled) and **more than one variable** (units differ), so the tests exercise
  the real shape rather than a single case.
- **CI runs everything here, offline.** Anything that needs the live service stays a probe, never a
  test.
- **This section is the plan and the fixtures; the detailed list of tests for each module is still a
  conversation** held when that module is built (the primary review gate in `CLAUDE.md`).

---

## 7. Design decisions

**Resolved (2026-08-27):**
- **Single vs multiple variables.** One variable returns a `DataArray`, several return a `Dataset`,
  via **two named functions** (`get_grid` / `get_grids`) rather than one overloaded function. General
  rationale: a single-variable grid is PRISM's atomic product (one variable per request and package),
  so the `DataArray` is the natural atom and the contract type, carrying its own units and provenance;
  fetching several variables at once is a common need, and since all PRISM variables for one
  date/region/resolution share the exact grid, a `Dataset` assembles them losslessly; and two
  functions, each with a single return type, read more clearly than one function whose return type
  depends on its argument. Two consequences the design must honour: **(a)** units and per-variable
  provenance (element, release date, grid count, dataset type, hash) live on each member `DataArray`;
  only the shared facts (region, resolution, date, day definition, package version, fetch time) go on
  the `Dataset`. **(b)** A multi-variable fetch is several downloads — cache each as it succeeds and
  raise naming any that fail; **never** return a partial `Dataset`. Variables are required (no
  default): defaulting to particular variables would bake a use-case assumption into a
  general-purpose library.

**Still open:**
- **Cache format** — Tim's call; hidden behind the `CacheBackend` interface (§2), so nothing above it
  changes with the decision.
- **Output shape** — Tim's call; the proposed `(time, y, x)` is very likely, so most code can assume
  it with low rework risk.
- **API shape (remaining).** A `Client` object vs. module-level functions; how the cache and pacing
  are configured; sync-only now vs. an opt-in async variant later. *Lean:* offer both a `Client` (for
  configured use) and thin module functions that delegate to a default `Client`; take configuration
  from constructor arguments, with an environment variable only for the cache location; ship sync-only
  for `0.1.0` and revisit async only if a real need appears (the serial, 2-second-paced fetch
  discipline discourages parallelism anyway).
- **Pinned regression values.** *Approach:* pin a few decoded values from a fixture grid as expected
  outputs, so any change that alters numbers fails a test and forces a deliberate `### Changed
  numerics` changelog entry (the versioning policy). The pins are updated only when a change is
  intended — which is the point.

---

## 8. Build order

Inside-out, from requirements §11, each module landing with its tests behind the step where we agree
on the list of tests before writing them:

1. **`_endpoints`** — pure, cheap, no downloads; pins the URL shapes first.
2. **`_fetch` + `_cache`** — the network layer and the store, with the `releaseDate`/`gridCount`
   version logic early (cheap metadata, no big downloads).
3. **`_package`** — unzip and parse, against synthetic fixtures.
4. **`_normalize`** — the contract in code; where the output-shape decision lands.
5. **`_subset`** — local bbox / polygon / point.
6. **`test_day_boundary`** — the format check, once the decode path exists.

The public API in `__init__` is assembled as the modules land. A minimal, tested `0.1.0` — enough of
this path to fetch, decode, and cache one grid correctly — is what claims the name; the fuller surface
follows.
