# prism-climate — Design

**Status:** The library this describes is implemented and tested. Its signatures can still change
while the package is on 0.x. The transport, cache-format, and output-shape decisions are resolved
(§7).

**What this document is.** `requirements.md` says *what* the library must do and why. This says
*how* the code is organized and works — module boundaries, function signatures, internals, and the
testing approach. Where the two disagree, that is a bug to fix, not a difference to live with.

**Everything here is now settled.** The output shape `(time, y, x)` was confirmed in review — the
normalize step and the public API are both written to it. The grid transport is **FTP** and the store
is a user-managed **destination directory**, not a mandatory cache: the FTP egress probe passed on
2026-08-29 (requirements §9, "Decisions on record"; probes/findings.md §5), which resolved
both the transport question and what had been the open cache-format question (the answer: a directory
of cropped grids plus a `manifest.json`). This design is written to those.

Everything else is pinned by the requirements and the probe findings, so the rest of the design is
written now.

---

## 1. Architecture at a glance

One split organizes the whole library: a **network-and-store layer** that talks to PRISM and writes
bytes to disk, kept apart from a **pure transform layer** that turns bytes into `xarray` objects with
no network. The transform layer takes and returns arrays and dictionaries only, so it is tested
against hand-built fixture packages with no live service — which is most of the library's logic.

`__init__` orchestrates both paths below; `_store` checks the manifest to decide which one a request
takes.

```
 fetch(dest, …) / open(dest) / Destination methods    ← public API (__init__) drives both paths
        │
        ▼
   _store: is this date/element already on disk (per the manifest)?

 WRITE PATH — a miss; the only path that hits the network:
   _fetch: FTP RETR (primary)  ◀── _endpoints builds the FTP path / mirror URL   [network layer]
        └ HTTPS mirror GET (fallback for bytes); web service releaseDate / gridCount (metadata)
     → a whole-CONUS .zip grid package
   _package:   unzip → parse .info.txt / .stn.csv → COG             [pure transform]
   _normalize: COG → DataArray (CRS, NaN, units, provenance attrs)  [pure transform]
   _subset.crop_bbox: clip the decoded grid to the destination's extent   [pure transform]
   _store.write: write the cropped .tif + ancillary files, update the manifest

 READ PATH — a hit, and every to_dataarray / to_dataset / extract_points; no network:
   _store.read → _package → _normalize: the stored crop → DataArray
   _subset (on read): mask outside/inside a geometry / extract points
   one variable → DataArray ;  several → a Dataset ;  points → (time, point)
```

The two package halves meet only at the data contract (§3): this library produces contract-shaped
`xarray` objects; the consuming package reads them. The two never import each other.

**Module map** (private, underscore-prefixed; the layout is fixed in requirements §10):

| Module | Layer | Job |
| --- | --- | --- |
| `_endpoints` | pure | build every file path (FTP + mirror) and metadata URL |
| `_fetch` | network | files: FTP primary + HTTPS-mirror fallback; metadata: web service; under the fetch discipline |
| `_store` | network-adjacent | write grids to the destination directory; decide staleness without re-downloading |
| `_package` | pure | unzip and parse a grid package |
| `_normalize` | pure | package → `DataArray` with provenance |
| `_subset` | pure | crop to extent, polygon mask, point extraction |
| `__init__` | public | the API surface |

---

## 2. Module-by-module design

For each module: its job, its key signatures, what it returns, what it deliberately does not do, and
how it is tested. Pure-logic modules first (easiest to pin), then the network ones.

### `_endpoints.py` — file paths and metadata URLs (pure)

Builds every file path and metadata URL as string work, with no network. It is the one place that
knows PRISM's path shapes: the file tree, the metadata web service, the resolution-token quirk (the
request path uses `4km`/`800m`; filenames use `25m`/`30s`), and the corrected tree order.

```python
def ftp_grid_path(element: str, date: str, res: str = "800m", region: str = "us",
                  dataset: str = "an") -> str: ...        # primary: the FTP tree path (time series)
def mirror_grid_url(element: str, date: str, res: str = "800m", region: str = "us",
                    dataset: str = "an") -> str: ...      # fallback: the same tree path on the HTTPS mirror
def ftp_normals_path(element: str, period: str, timestep: str,
                     res: str = "800m", region: str = "us") -> str: ...   # normals, same tree
def mirror_normals_url(element: str, period: str, timestep: str,
                       res: str = "800m", region: str = "us") -> str: ...
def releasedate_url(element: str, date: str, res: str = "800m", region: str = "us",
                    *, date2: str | None = None, as_json: bool = False) -> str: ...   # web service (metadata)
def gridcount_url(element: str, date: str, region: str = "us") -> str: ...  # web service; no res segment
```

- **The FTP path and the mirror URL are the same tree path under two prefixes** —
  `ftp://prism.oregonstate.edu/…` and `https://data.prism.oregonstate.edu/…` — built from one internal
  helper, so a fallback fetches the identical file. The metadata URLs are the separate web service
  (`services.nacse.org`); the library never builds a `/data/get/` file URL.
- **The tree path uses the live order**, `time_series/<region>/<dataset>/<res>/<element>/<timestep>/<year>/prism_<element>_<region>_<resToken>_<date>.zip`
  — the `dataset` segment (`an`/`lt`, defaulting to `an`) comes **before** resolution, correcting the
  FTP PDF, which has them the other way (the PRISM-facts section of requirements, §2). Building from
  the PDF order returns a `550 No such file or directory`, so this is pinned here and tested.
- `date` is `YYYYMMDD` / `YYYYMM` / `YYYY` for the time series; the normals `period` uses the 2020
  placeholder year (`20200501` / `202005` / `2020`) and `timestep` is `daily` or `monthly`.
- **Validation belongs here:** an unrecognized element, region, or resolution raises rather than
  building a doomed path (the never-default rule). Date-range and timestep validity are checked too.
- **Returns:** an FTP path, an HTTPS-mirror URL, or a metadata URL — all strings.
- **Does not:** touch the network; know anything about the store or decoding.
- **Tested:** pure string assertions — every documented file path and metadata URL (including a check
  that the tree path puts `dataset` before `res`, matching the live tree, not the PDF, and that the
  FTP path and mirror URL resolve to the same file), and the cases that should raise an error (an
  unknown element, region, or resolution).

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
                 release_date: str | None, grid_count: int | None,
                 provisional_cutoff: str | None) -> xr.DataArray: ...
def stack_time(grids: Sequence[xr.DataArray]) -> xr.DataArray: ...     # a range → (time, y, x)
def assemble_cube(grids: Iterable[xr.DataArray], *, count: int) -> xr.DataArray: ...  # the same
                                                                       # cube, allocated once
def to_dataset(grids: Sequence[xr.DataArray]) -> xr.Dataset: ...       # several variables → Dataset
```

- Opens the COG with `rioxarray`, so CRS, coordinates, and the nodata value all come from the raster
  itself; the nodata cells become `NaN` (PRISM's COGs declare their nodata as `-9999` — verified on
  every probed grid, probes/findings.md §0 and requirements §3 — but the library reads it from the
  raster rather than hardcoding it). Then it sets `units` from the per-element units map (if the element isn't in the
  map, it raises an error instead of guessing a unit).
- Stamps the provenance — for a time-series grid: `units`, `prism_element`, `prism_region`,
  `prism_resolution`, `prism_release_date`, `prism_grid_count`, `prism_provisional_cutoff`,
  `prism_dataset_type`, `day_definition` and `prism_day_definition`, `fetch_datetime`,
  `content_sha256`,
  `prism_climate_version` (the §3 table is the authoritative list of each and where it comes from).
  What varies per date becomes a `time` coordinate in `stack_time`, for one date as for many; the
  rest stay attributes. Normals get the `prism_normals_period` /
  `prism_normals_version` variant, with the period read from the FGDC `.xml` rather than a `.info.txt`
  field.
- **Two ways to join a range, one answer.** `stack_time` takes a sequence and concatenates it.
  `assemble_cube` takes the grids one at a time and writes each into an array allocated up front,
  which is what `Destination` reads through — see the decision on reading a destination without
  duplicating it, below. Both return the same cube; the tests pin that with `assert_identical`
  rather than field by field.
- **Output shape `(time, y, x)` — confirmed in review.** A single grid is `time`-length 1; a range
  is concatenated along `time`; `to_dataset` combines variables, putting shared attributes on
  the `Dataset` and per-variable attributes (units, element, release date, grid count, dataset type,
  hash) on each member (§3, §7).
- **Returns:** an `xarray.DataArray` for one grid; `to_dataset` returns an `xarray.Dataset`.
- **Does not:** compute anything (no GDD, no aggregation), subset, or fetch.
- **Tested:** contract checks — dims, `units`, `NaN` handling, every provenance attribute — against
  fixtures, at both resolutions and for more than one variable.

### `_subset.py` — spatial operations (pure)

Runs at two moments, both local: cropping a grid **to the destination extent as it is fetched**, and
masking or extracting **on read**. It never re-fetches.

```python
def bbox_of(geometry: GeometryInput, *, buffer: float | None = None
            ) -> tuple[float, float, float, float]: ...                    # union → bbox (+ buffer)
def crop_bbox(da: xr.DataArray, bbox: tuple[float, float, float, float]) -> xr.DataArray: ...  # at fetch
def mask_geometry(da: xr.DataArray, geometry: BaseGeometry, *, mode: MaskMode) -> xr.DataArray: ...  # on read
def extract_points(da: xr.DataArray, points: Sequence[PointInput], *,
                   ids: Sequence[str] | None = None, crs: str = "EPSG:4326") -> xr.DataArray: ...  # → (time, point)
```

- **`bbox_of` computes the fetch extent.** It unions the input geometry — a polygon, multipolygon, a
  list of them, or a point (points are degenerate polygons) — and returns its bounding box plus a
  small **buffer** (`buffer=None` in the signatures means half a cell, so a point or edge exactly on a
  cell boundary is not lost to a rounding hair; pass `0.0` to disable it). `crop_bbox` crops a decoded
  grid to that box; this is what runs at fetch time so the store keeps only the destination's area, not
  full CONUS (the flow figure, §1).
- **`mask_geometry` runs on read.** `mode="outside"` sets cells outside the geometry to `NaN`, so the
  result follows the polygon's own boundary rather than its bounding box; `mode="inside"` cuts a hole.
  Both vectorize over a multipolygon or a list of geometries the same way (`rioxarray`/`shapely`). A
  raster is always rectangular, so a mask fills cells with `NaN`; it never shrinks the grid.
- **`extract_points` returns `(time, point)`.** It takes one or more points and returns the
  **nearest-cell** value on every date — no interpolation, which would invent a value PRISM never
  modeled. It adds the two things that otherwise go silently wrong: the **CRS transform** (points
  default to lon/lat, `EPSG:4326`), and **flagging points outside the grid** — their value is `NaN`,
  but so is ocean, so the ids are named in an attribute rather than merged with real missing data. The
  result's coordinates carry both the requested lon/lat and the actual cell centres, so the snap is
  inspectable.
- **A point series is built grid by grid, never from a finished cube.** `Destination.extract_points`
  decodes one stored grid, samples the cells out of it, keeps the row of numbers, and drops the grid
  before opening the next. Sampling and joining commute, so the answer is the one a joined cube
  would have given — see the decision on what a point series costs, below.
- **Returns:** a contract-shaped `DataArray` (a `(time, point)` array from `extract_points`); output
  keeps the CRS and the provenance attributes.
- **Does not:** aggregate (zonal statistics are the caller's job), interpolate, or reproject beyond
  exposing the CRS.
- **Tested:** a small known grid, asserting the crop window and the buffer; the polygon mask using an
  **irregular polygon (a real geojson), not a rectangle**, so cells outside it come back `NaN`, in
  both `outside` and `inside` modes; and that `extract_points` returns the nearest cell (never an
  interpolation), flags a point off the grid, and accepts a point as `lon`/`lat` and as a shapely
  `Point`.

### `_fetch.py` — file transport (FTP primary, HTTPS-mirror fallback) and metadata (network)

The only module that makes network calls. Files come over FTP, with the HTTPS mirror as the fallback;
the web service is metadata-only. Every rule in the fetch-discipline section (requirements §6) lives
here.

```python
class FtpTransport:                         # one anonymous control connection, reused across a run
    def __enter__(self) -> "FtpTransport": ...
    def retr(self, path: str) -> Fetched: ...          # one file; opens a fresh passive data connection
    def __exit__(self, *exc) -> None: ...

def fetch_mirror(url: str, *, timeout: float = 120.0) -> Fetched: ...       # one file over the HTTPS mirror (fallback)
def fetch_metadata(url: str, *, timeout: float = 60.0) -> str: ...          # releaseDate / gridCount (web service)
```

- **FTP is the primary path.** `FtpTransport` opens one anonymous, passive-mode control connection to
  `prism.oregonstate.edu` (identified by a role address as the login password) and **reuses it across
  a run**; each `retr` opens a fresh passive data connection for one file. FTP has **no
  bulk/directory download**, so a range is a loop of `retr` calls (the range-fetch requirement, F2),
  not a folder pull.
- **The HTTPS mirror is the fallback.** When an FTP connection can't be opened, `fetch_mirror` does a
  plain GET of the same file from `data.prism.oregonstate.edu` (the mirror URL from `_endpoints`).
  Same tree, same bytes, no per-file cap — so there is no rate-limit refusal to detect and no
  `RateLimitRejection`; the library never touches the web service's file endpoint.
- **Metadata stays on the web service.** `fetch_metadata` hits releaseDate/gridCount at
  `services.nacse.org` and never downloads a file.
- **Politeness, not a throttle.** Neither file path has a per-file cap, but PRISM blocks by IP, so
  pace and stay serial on both; back off (exponential) on 5xx/timeouts (the mirror) and transient FTP
  errors; never retry in a tight loop. Identify on every request — `User-Agent` on the HTTPS calls,
  the role address as the FTP password.
- **Normals ride the same paths.** A normal is fetched by `retr` (or `fetch_mirror` on fallback) from
  the normals tree path, exactly like a time-series grid.
- **Resumable range:** a range fetch is a loop over dates, and each date checks the store first — so
  after an interruption the dates already written are skipped and the loop resumes at the first
  missing date. The manifest is the progress marker; nothing separate records it.
- **Returns:** a `Fetched` (the raw `.zip` bytes, the filename, and the status) for a file;
  `fetch_metadata` returns the response text.
- **Does not:** decode, crop, decide staleness, or parallelize by default. (The write path —
  package → normalize → crop → store — is sequenced by the `__init__` orchestration, not by `_fetch`;
  see the flow figure in §1.)
- **Tested:** the tests swap the real FTP and HTTPS calls for stand-ins that return prepared
  responses, so they run offline — checking that one `FtpTransport` serves many `retr`s, that the
  mirror fallback fetches the same file when FTP is unavailable, and that an interrupted range re-run
  fetches only the dates still missing. Never against the live service.

### `_store.py` — the destination directory and its manifest (network-adjacent)

The primary interface, and where the FTP swap changed the design most. Over FTP a miss costs latency,
not the ability to fetch a grid today, so the store is an ordinary convenience — a directory the user
controls — not a mandatory cache. But which grid *vintage* it serves still changes a user's numbers,
so staleness is still decided without re-downloading.

```python
GridKey = tuple[str, str, str, str, str]    # (element, region, resolution, date, dataset_type)

@dataclass
class ManifestEntry:
    dataset_type: str               # PRISM_DATASET_TYPE, verbatim
    content_sha256: str             # hash of the FULL downloaded .tif (before cropping) — provenance
    release_date: str | None
    grid_count: int | None
    provisional_cutoff: str | None  # the stable/provisional cutoff when fetched — keeps the flag re-evaluable (§3)

@dataclass
class Manifest:
    region: str
    resolution: str
    geometry: dict                  # GeoJSON — the one extent this destination covers (F5)
    entries: dict[GridKey, ManifestEntry]

class Store:                        # a directory on disk; open() reads its manifest
    def has(self, key: GridKey) -> bool: ...
    def read(self, key: GridKey) -> GridPackage: ...         # the cropped .tif + its ancillary files
    def write(self, key: GridKey, pkg: GridPackage, *, content_sha256: str,
              release_date: str | None, grid_count: int | None,
              provisional_cutoff: str | None) -> None: ...
    def remove(self, *, dates=None, elements=None) -> list[GridKey]: ...
```

- **A directory of cropped grids plus one `manifest.json`.** Each grid is stored cropped to the
  destination extent (the flow figure, §1), with its ancillary files kept as provenance (the
  preserve-ancillary-files requirement, F7). No
  eviction, no size limits, no SQLite index — those are deferred (`docs/todo.md`). The format that
  was an open call is settled by the FTP swap: the plainest thing that works, so a concrete `Store`
  replaces the pluggable `CacheBackend` protocol the HTTP design carried.
- **The content hash is of the *full downloaded* `.tif`, computed before cropping**, so
  `content_sha256` still identifies the exact source grid even though the stored raster is the crop —
  keeping the provenance attr meaning what the data contract (§3) says it means. Two consequences to
  state plainly: it **can't be recomputed from what's on disk** (the stored `.tif` is the crop, so the
  hash is a source-identity claim, not a checksum of the file), and the kept `.stx` / `.tif.aux.xml`
  statistics describe the **full source grid, not the crop**.
- **One geometry per destination.** The manifest records the extent as GeoJSON, fixed at the first
  fetch and inherited by later ones; a different area is a different destination. The per-grid key
  carries no spatial component because every grid in the destination shares that one extent.
- **Freshness is decided by the `releaseDate` service, never by re-downloading:** compare a stored
  grid's release date against the live one; a grid that meets the stable definition (grid count maxed,
  release date settled) is not re-fetched. **Reading from the store touches no network**; a version
  check may.
- **`is_provisional`** is derived from the manifest, so a user can ask which stored grids may still move.
- **No session state.** `open(dest)` reads the manifest and returns a handle indistinguishable from
  the one a fetch returned (`__init__`, below), so a long-running process and a fresh one never
  disagree about what the destination holds.
- **Returns:** `Store.read` returns a `GridPackage` (the cropped grid and its ancillary files);
  `Store.has` a bool.
- **Tested:** a stored grid is served with no network call (the test asserts the network stand-in was
  never touched); the staleness check re-fetches only when a stubbed `releaseDate` has advanced; a
  grid written then read comes back identical; and the manifest round-trips its geometry and release
  dates.

### `__init__.py` — the public surface

The API sketched in requirements §7, finalized. A **fetch defines a destination** — an area plus
dates written to a directory — and everything else reads from that destination handle. Type aliases
keep the signatures short:

```python
GeometryInput = BaseGeometry | Sequence[BaseGeometry] | str | Path | GeoDataFrameLike
PointInput    = tuple[float, float] | Point
MaskMode      = Literal["outside", "inside"] | None

def fetch(dest: str | Path, *, element: str | Sequence[str], dates: str | Sequence[str],
          geometry: GeometryInput | None,       # required; None keeps the grid as served
          res: str = "800m", region: str = "us",
          dataset: str = "an", buffer: float | None = None,
          replace: bool = False) -> "Destination": ...   # element: one variable or a list
def open(dest: str | Path) -> "Destination": ...      # read the manifest for a local destination directory
def provisional_boundary(element: str, *, res: str = "800m", region: str = "us") -> str: ...

class Destination:
    geometry: BaseGeometry                            # what this destination covers (from the manifest)

    def fetch(self, *, element: str | Sequence[str], dates: str | Sequence[str],
              replace: bool = False) -> "Destination": ...        # extend; geometry inherited
    def fetch_normals(self, *, element: str, timestep: str, period: str) -> "Destination": ...

    def dates(self, *, element: str | None = None) -> list[str]: ...  # what it holds, no network
    def to_dataarray(self, element: str, *, dates=None, start=None, end=None,
                     geometry: GeometryInput | None = None,
                     mask: MaskMode = None) -> xr.DataArray: ...   # one variable
    def to_dataset(self, elements: Sequence[str], *, dates=None, start=None, end=None,
                   geometry: GeometryInput | None = None,
                   mask: MaskMode = None) -> xr.Dataset: ...       # several variables
    def extract_points(self, points: Sequence[PointInput], *, dates=None, start=None, end=None,
                       ids: Sequence[str] | None = None,
                       crs: str = "EPSG:4326") -> xr.DataArray: ...            # (time, point)

    def release_info(self, *, element: str | None = None) -> list[ReleaseInfo]: ...  # from the manifest, no network
    def check_updates(self, *, element: str | None = None) -> list[GridKey]: ...     # one ping: re-released grids
    def remove(self, *, dates=None, elements=None) -> list[GridKey]: ...      # returns what it removed
    def destroy(self) -> None: ...                                            # remove the whole destination
```

- **A fetch defines the extent, not a mask.** `fetch` unions `geometry`, takes its bounding box plus
  `buffer`, crops each grid to that box, and writes it (the store, above; the fetch-defines-extent
  requirement, F5). It does **not** mask by
  default — the stored raster is the rectangle, so a mask nobody planned at fetch can still be applied
  on read.
- **`geometry` is required, and set once.** It is stored in the manifest and inherited by later
  `Destination.fetch` calls; it may **not** be re-passed to `fetch`, because comparing two geometries
  for equality is unreliable (vertex order, winding, a CRS round-trip in the last decimal). A different
  area is a different destination. `geometry=` accepts a shapely object or a sequence of them, a path
  to GeoJSON, or anything duck-typing as a GeoDataFrame (it has `.geometry` and `.crs`); ids come from
  `id_field=` for a path or a parallel `ids=` for shapely objects, and passing both raises.
- **One variable vs. several.** `to_dataarray` returns a `DataArray` (PRISM's atomic product);
  `to_dataset` assembles several variables that share the grid into a `Dataset`, with per-variable
  provenance on each member (§3, §7). Elements are **required** — a default set would bake a use-case
  assumption into a general-purpose library.
- **Masking is a load-time enum**, `mask="outside" | "inside" | None`, optionally against a different
  `geometry` than the fetch extent — one enum with no invalid combination, rather than two booleans
  that only make sense together. A geometry wider than the stored extent raises rather than silently
  returning less.
- **`replace=True`** re-fetches grids PRISM has re-released (a version bump); it is atomic per grid, so
  a half-finished replacement never leaves a date missing entirely.
- **`open` on a remote URI is read-only.** Building a destination locally, publishing it to object
  storage, and opening it read-only from a URI is a deferred capability (`docs/todo.md`); the library
  never writes to a remote store, so a remote handle raises on `fetch`/`remove`/`destroy`.
- **Configuration and concurrency.** The `Destination` *is* the configured object — there is no
  separate `Client`. Pacing and the anonymous-FTP identity are set by argument, with an environment
  variable only for a default destination root; the surface is **sync-only** for 0.1, since the
  serial, paced discipline discourages parallelism anyway.

---

## 3. The data contract, in code

The contract (requirements §3) is the whole interface to the consuming package; it must be produced
identically every time. Each output is an `xarray.DataArray` with dims `(time, y, x)` for a grid
(`(time,)` for one extracted point, `(time, point)` for several), `NaN` for missing, coordinates
carrying the CRS, and the provenance attributes below.

**Where each provenance value comes from:**

| attr | source |
| --- | --- |
| `units` | the per-element units map in `_normalize` (never inferred) |
| `prism_element`, `prism_region`, `prism_resolution` | the request |
| `prism_release_date` | the `releaseDate` service (stored in the manifest) |
| `prism_grid_count` | the web service — read from the `releaseDate` response's grid-count field (one call gets the release date and the count together); the `gridCount` endpoint returns the same number. Never the package's `PRISM_DATASET_RELEASE_NUMBER` field. |
| `prism_provisional_cutoff` | the stable/provisional cutoff date when fetched — stored so a `provisional` flag stays re-evaluable (requirements §3, F4) |
| `prism_dataset_type` | `PRISM_DATASET_TYPE` from `.info.txt`, verbatim |
| `day_definition`, `prism_day_definition` | the same constant `"24h ending 1200Z on the labeled date"`, stamped under both names — the neutral one is what a consumer reads, the prefixed one is the older name and is kept |
| `fetch_datetime` | set at retrieval |
| `content_sha256` | hash of the full downloaded `.tif` bytes (before cropping) |
| `prism_climate_version` | the package version |

**Units map** (requirements §2): `ppt` → `mm`; `tmin`/`tmax`/`tmean`/`tdmean` → `degC`; `vpdmin`/
`vpdmax` → `hPa`; the solar normals → `MJ m-2 day-1`, and `soltrans` → dimensionless. An element not
in the map raises.

**Normals variant:** drop `prism_release_date`, `prism_grid_count`, and `prism_provisional_cutoff`;
add `prism_normals_period` (from the `.xml`) and `prism_normals_version` (from `PRISM_DATASET_VERSION`).
`prism_dataset_type`
stays the verbatim compound token.

**`Dataset` attribute placement** (§7): because units and provenance differ per variable, they live
on each member `DataArray`; only the facts shared by every variable in the set — region, resolution,
day definition, package version — go on the `Dataset`. (`fetch_datetime` is *not* shared: it varies
per grid, so it stays with the per-date provenance — see §7.)

**Provenance survives a subset.** `crop_bbox`, `mask_geometry`, and `extract_points` carry the
attributes through unchanged; the transform functions copy attributes explicitly rather than relying
on xarray's attribute handling, which drops them under many operations.

---

## 4. Version awareness and staleness

- **`provisional_boundary`** returns the newest data date currently at the maximum grid count — one
  `releaseDate` range walk finds it. Anything after it is provisional. The boundary is a queried date,
  not a hardcoded window.
- **`release_info`** returns, per date, the release date, the grid count (1–8), and a `provisional`
  flag, all from one `releaseDate` range call — so a consumer decides when to re-fetch without
  downloading a grid.
- **Store staleness** compares a stored grid's release date against the live one; if it has advanced
  (a re-model, or a bulk reprocess of an already-stable grid), the grid is re-fetched. The grid count
  classifies provisional vs. stable; the release date detects a re-release.
- **Normals do not participate.** They carry no grid count and no release date, so there is nothing
  to poll; a stored normal is used as-is, and its recorded version is how a later vintage is noticed.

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
    └── MalformedPackage      # missing .tif or ancillary files
```

- The transient/permanent split tells a caller whether a retry is even sensible.
- `GridUnavailable` is the distinct **terminal "unavailable after retries"** error, so a caller can
  decide how to handle a gap — gap tolerance and imputation are the caller's concern, not the
  library's — and the library never returns an empty grid in its place.
- **File-transport failures map onto the same taxonomy.** A `550 No such file or directory` (FTP) or a
  `404` (the HTTPS mirror) for a date PRISM hasn't published is `GridUnavailable`; a dropped connection
  or timeout is a `TransientError`. There is **no `RateLimitRejection`** — the library never downloads
  from the rate-limited web-service file endpoint (§2), so that refusal cannot occur.

---

## 6. Testing strategy

- **The split.** Pure-logic unit tests (`_endpoints`, `_package`, `_normalize`, `_subset`) need no
  network. Network tests swap the real FTP and HTTPS calls for offline stand-ins: store-behavior tests
  assert a served grid never hits the network and that staleness logic is correct against a stubbed
  `releaseDate`; fetch tests check FTP connection reuse across many `retr`s, that the mirror fallback
  fetches the same file when FTP is unavailable, and that a range resumes at the first missing date.
  The day-boundary test is a format check that a decoded grid stamps `prism_day_definition` and keeps
  PRISM's own date label.
- **The synthetic fixture builder.** A helper hand-builds a tiny but valid grid package — a small
  `.tif` plus a real `.info.txt`, `.stn.csv`, and `.xml`, zipped — so the transform layer is tested
  with no live service and no committed PRISM grid. It builds both the time-series and normals shapes.
- Fixtures cover **both resolutions** (4km and 800m differ in size, and 800m is the native model
  output while 4km is upscaled) and **more than one variable** (units differ), so the tests exercise
  the real shape rather than a single case.
- **A workflow (walkthrough) test at the public boundary.** Per-method unit tests answer "does each
  method work in isolation?", called the way the *implementer* thinks — which let bugs hide in the
  seam between the public API and a real user's sequence (a `remove` that ignored the dashed date form
  the docs show; a `fetch` that took only one variable). `tests/test_walkthrough.py` closes that gap:
  it walks the getting-started guide's public-API sequence the way a user types it — dashed dates,
  element lists, chained calls, reopen/remove/destroy — asserting shapes and behaviour (not live
  values) against the offline stand-ins. Two rules it encodes: **test the public method with its
  documented input forms** (not the internal token form), and **exercise realistic multi-step
  sequences**, not only isolated calls.
- **CI runs everything here, offline.** Anything that needs the live service stays a probe, never a
  test. The one live counterpart to the walkthrough is `probes/probe_getting_started_smoke.py`, which
  runs the guide's actual blocks against real PRISM and asserts the *values the guide prints*, so a
  drift between the guide and reality fails loudly — run by hand before a release, never in CI.
- **Tests read today from UTC, never from the machine.** The library reads today from UTC, because a
  PRISM day ends at 12Z (12:00 UTC) and this project's rules forbid inferring the day boundary. A
  test that read its own from `date.today()` disagreed with the code it was testing for the hours
  between UTC midnight and local midnight, and two tests failed every evening west of Greenwich
  while passing on every CI runner, which is UTC. So tests call `tests/_clock.py:utc_today` instead.
  `tests/test_clock.py` checks that three ways: it re-runs the affected tests in a subprocess pinned
  to UTC-11 and to UTC+13, it checks that the helper returns the same date in both zones where the
  local clock returns different ones, and it scans the suite for anyone reading the machine's clock
  again. The zone has to be set before the process starts, because Windows has no `time.tzset`.
- **This section is the plan and the fixtures; the detailed list of tests for each module is still a
  conversation** held when that module is built (the primary review gate in `CLAUDE.md`).

---

## 7. Design decisions

**Resolved (2026-08-27):**
- **Single vs multiple variables.** One variable returns a `DataArray`, several return a `Dataset` —
  now via two methods on the destination handle, `to_dataarray` / `to_dataset` (§2), rather than one
  overloaded call. Rationale: a single-variable grid is PRISM's atomic product (one variable per
  request and package), so the `DataArray` is the natural atom and the contract type, carrying its own
  units and provenance; fetching several variables that share a grid is common, and a `Dataset`
  assembles them losslessly; and two methods, each with a single return type, read more clearly than
  one whose return type depends on its argument. Two consequences the design honours: **(a)** units
  and per-variable provenance (element, release date, grid count, dataset type, hash) live on each
  member `DataArray`; only the shared facts (region, resolution, date, day definition, package
  version, fetch time) go on the `Dataset`. **(b)** A multi-variable fetch is several downloads —
  **store** each as it succeeds and raise naming any that fail; **never** return a partial `Dataset`.
  Variables are required (no default): defaulting to particular variables would bake a use-case
  assumption into a general-purpose library.

**Resolved (2026-08-29) — the FTP swap:**
- **FTP transport, no mandatory cache.** Grids come over anonymous FTP; the store is a user-managed
  destination directory, not a mandatory cache (requirements §9, "Decisions on record", and
  probes/findings.md §5). The twice-per-day rate limit stops driving the architecture, which is
  what reshaped `_fetch`, `_store`, `_subset`, and the public API above.
- **Store format — a directory of cropped grids plus one `manifest.json`.** This settles the
  cache-format question: with no mandatory cache there is no case for a SQLite index, so the plainest
  thing wins; eviction, size limits, and an index are deferred (`docs/todo.md`).
- **API shape — the destination handle.** The old "`Client` object vs. module-level functions"
  question resolves to a single answer: module-level `fetch`/`open` return a `Destination` that *is*
  the configured object (§2). Configuration is by argument, with an environment variable only for a
  default destination root; the surface is sync-only for 0.1, since the serial, paced fetch discipline
  discourages parallelism anyway.

**Resolved by review:**
- **Output shape.** Confirmed `(time, y, x)` (requirements §9, "Decisions on record"), so the code is written to it.

**Decided, built later (not an open question — an approach to implement):**
- **Pinned regression values.** *Approach:* pin a few decoded values from a fixture grid as expected
  outputs, so any change that alters numbers fails a test and forces a deliberate `### Changed
  numerics` changelog entry (the versioning policy). The pins are updated only when a change is
  intended — which is the point.

**Resolved during implementation (first build):** small refinements the code forced, recorded so the
spec and the code agree.
- **The store lookup key is `(element, region, resolution, date)`, four fields, not the five the
  `_store` sketch listed.** A grid's `dataset_type` cannot be known before it is fetched, so it
  cannot be part of the key you look up "do I already have this date?" with. It stays a field on the
  `ManifestEntry` (stored verbatim), exactly as the entry sketch already had it — so nothing is lost,
  the redundancy is just removed.
- **`extract_points` and `release_info` take an explicit `element`.** A destination can hold several
  variables, so a point series or a release-date query has to say which one. The illustrative sketch
  in requirements §7 omitted it; the code requires it.
- **The half-cell fetch buffer is resolved in the public `fetch`, not in `_subset.bbox_of`.**
  `bbox_of` is pure and does not know the grid's cell size, so `buffer=None` means "no buffer" there;
  `fetch` computes half a cell from the resolution and passes it explicitly. Same result, cleaner
  layering.
- **The decoder self-checks the contract.** `to_dataarray` raises rather than return an array missing
  `units` or either name for the day definition — the "fail loudly, never ship a non-contract array"
  rule (§6) applied to our own output.
- **`fetch` accepts several variables in one call — `element` may be a list.** This honours the
  "Single vs multiple variables" decision above, consequence (b): a multi-variable fetch is several
  downloads (PRISM serves one variable per file), each **stored as it succeeds**, so a mid-fetch
  failure leaves the variables already fetched on disk and raises naming the one that failed — never
  a silently partial destination. (The first build shipped `element` as a single string and had this
  only on the *read* side via `to_dataset`, which combines already-stored variables; that left the
  multi-variable *fetch* the decision calls for unbuilt. This closes that gap.)
- **A destination is either time-series or normals, never both — reverses the §7 sketch.** The
  sketch had `Destination.fetch_normals` add a normal into a time-series destination. That mixes two
  things that don't belong together: a normal is keyed by a 2020 placeholder date, so it would stack
  onto a run of real dates in `to_dataarray`, and a monthly normal token like `202005` can even
  collide with a real monthly grid for 2020-05. So the store records a `kind` (`"time_series"` /
  `"normals"`), a module-level `fetch_normals` creates a normals destination, and each kind refuses
  the other's fetch. Keeping them in separate directories is cleaner than tagging every entry and
  widening the store key.
- **`fetch` takes a contiguous `start`/`end` range as well as `dates`.** Requirements F2 asks for
  "a contiguous date range *or* an explicit list"; the range form is `start`/`end` (expanded at the
  timestep the format implies), exactly one of the two forms per call. The list form (contiguous or
  scattered) is unchanged.

**How a cube carries per-date provenance — settled.**
`release_date`, `grid_count`, `content_sha256`, and `dataset_type` genuinely differ per date, and a
scalar attribute cannot hold several. They are **`time`-indexed coordinates** — non-dimension
coordinates that ride the `time` axis and stay aligned to each date under `.sel` — so a consumer
reads any of them by name, e.g. `cube.sel(time=d)["prism_release_date"]`.

**For one date as for many.** A single grid could hold them as scalar attributes without collision,
and an earlier version did. But then the *location* of a fact depended on how many dates the caller
happened to ask for, and the uniform read raised rather than answering:

```python
cube.sel(time=d).coords["prism_release_date"]   # KeyError when the cube holds one date
```

Every consumer would need `if "prism_release_date" in cube.coords`, and the defensive version is
easy to get subtly wrong — the attribute branch has no date to check against, so asking a
single-date cube for a *different* date returns the wrong day's provenance instead of raising.
Worse, the branch lands in the least-exercised path: a caller repairing one revised day fetches
exactly one date, which is when provenance matters most, because it is the thing being checked.

A one-element coordinate is still a coordinate, so promoting always leaves one code path.

The remaining shape note is that in a **`Dataset` of several variables**, those per-date
coordinates are **scoped by variable name** (`tmin_prism_release_date`, `tmax_prism_release_date`),
because a `Dataset` shares one coordinate namespace and two variables' per-date provenance differ —
an unscoped coordinate collides on merge. So a consumer reads a variable's per-date release dates as
`ds["tmin_prism_release_date"]`.

Because §3 is the coupling with `gddkit`, this scheme is written into the §3 contract in this repo
and mirrored into `gddkit`'s README. It carried a "pending `gddkit` confirmation" marker while the
shape was open; the marker is gone, because promoting for one date as for many settles it — there is
one shape now, not one per grid count.

**Fixes from the first fresh-eyes review** (all now covered by tests):
- **`release_info`'s provisional flag uses the per-timestep maximum** (7 monthly, 8 daily), via the
  existing `_store.is_provisional`, instead of a hardcoded 8.
- **`provisional_boundary` caps its releaseDate range to PRISM's newest available date.** PRISM
  refuses a range that runs past the newest grid and names the last valid day in the body (§2); the
  walk reads that and retries. The cutoff is computed **once per fetch**. **Corrected
  2026-09-02:** PRISM writes that refusal in three shapes — day, month, and year — and only the
  day form was handled, so a window ending in a month PRISM had not published at all returned
  nothing. Because the walk always ends *today*, that is the state for the first day or two of
  every month, and it healed itself once a day was published: a failure that recurred monthly and
  passed every test run in between. Each shape names the valid range only for the level that was
  wrong, so one correction is never enough — capping the year leaves the month unknown and capping
  the month leaves the day unknown. The walk is therefore a **bounded loop** (at most three
  corrections), not a single retry with a wider pattern. See `probes/findings.md` §4.
- **Version metadata is best-effort, but loud.** All three version fields — release date, grid
  count, and provisional cutoff — behave alike: the grid download succeeds on its own (over FTP, a
  different host from the metadata web service), so a metadata outage does **not** abort the fetch.
  Instead the grid is stored, a `ProvenanceWarning` fires once for the fetch, and the missing fields
  are simply absent from the output — never a silent `None` that would read as real provenance. A
  re-run does not backfill an already-stored grid, so a deferred manifest-only repair pass is on the
  post-0.1 list (requirements, "Deferred to a later release"). (This reverses an earlier "fail
  loudly, abort the fetch" choice, on the reasoning that a working file download should not be killed
  by a metadata blip, and that all three version fields should share one policy.)
- **The warning reports what was observed; it does not name a cause.** *(2026-09-02.)* The first
  version of this message asserted "PRISM's metadata service was unavailable", which is an
  inference from one field being `None` — and at least three things produce that: a real outage, a
  parse failure, or a bug in the walk. It was wrong in the first case anyone hit, and it sent the
  reader to test a healthy network. It also named all three version fields with an "and/or"
  regardless of which were missing, and the lookups discarded the exception that would have said
  which. So: both lookups carry their reason back, the message names only the fields actually
  absent, and it carries the caught exception verbatim. It also **splits by source** — release
  date and grid count come from the per-date lookup, the cutoff from the boundary walk; they fail
  independently and a caller may tolerate one and not the other, so they are two warnings, not one.
- **`is_provisional` returns `bool | None`.** *(2026-09-02.)* A grid count of `None` means the
  metadata service was unreachable at fetch, so stability is *unknown*; returning `False` made that
  indistinguishable from settled, and a consumer deciding whether a day may still be revised would
  skip it. `release_info` now calls through instead of branching on `None` itself, so one place
  decides what unknown means. The trap this creates is that `not None` is `True`, so a stability
  filter must be written `is_provisional(...) is False` — `provisional_boundary`'s filter is, and a
  test holds it there.
- **The store holds every file PRISM ships, compressed — except the `.tif`.** *(2026-09-02.)*
  A grid package arrives zipped and the store writes its members out loose, so a destination
  held the *uncompressed* station roster: about 1.6 MB a grid, roughly three times a `.tif`
  cropped to a couple of counties. Storing members gzipped recovers most of that (2.6x on the
  roster, findings §6) and loses nothing — they are restored byte-for-byte on read. The `.tif`
  is deliberately left alone: a COG is already compressed, so gzipping it buys almost nothing,
  and it would stop a user opening the stored grid directly in a GIS, which is one of the things
  a destination directory is for.
- **`keep_station_list=False` declines the roster, and the manifest records that.**
  *(2026-09-02.)* Compression alone is not enough for a multi-decade backfill, and a consumer
  cannot prune afterwards: `Store.read` reads every name the manifest lists, so a deleted file
  is a hard failure rather than a smaller store. That strictness is worth keeping — it is what
  distinguishes a store somebody pruned from one that lost files to a bad copy — so absence has
  to be declared at fetch and recorded, not tolerated on read. The roster is the only member
  both large and droppable: `.tif`, `.info.txt` and `.xml` are required by the parser, and
  `.prj`, `.stx` and `.tif.aux.xml` are under 1 KB together. Declining it is a real trade, not a
  free saving: the roster is per-grid provenance, recording which stations were available to
  that day's model run, and it changes day to day (findings §6).
- **A second hash describes the stored bytes; `content_sha256` still describes the source.**
  *(2026-09-02.)* `content_sha256` hashes the full download, deliberately — it is a
  source-identity claim and is not recomputable from the stored crop. The consequence was that
  nothing described the bytes on disk, so a file truncated by a full disk or mangled by a bad
  copy still matched its recorded hash and nothing noticed. Each stored member now carries a
  hash of its own, and `Destination.verify()` re-reads and reports what no longer matches —
  `"missing"` for a file that is gone, `"changed"` for one whose bytes moved, since those are
  different problems with different fixes. Verification is **on demand**, not on every read:
  re-hashing every file on every decode is a cost paid constantly for a rare event. The hashes
  cover the *uncompressed* bytes, so they survive a change of compression setting. This lives in
  the manifest only — it describes the store, not the data, so the §3 contract is untouched.
- **A gap no longer ends a range: attempt everything, then raise once.** *(2026-09-02.)*
  A date the file tree will not serve used to end the whole fetch at the first one. Everything
  already downloaded stayed on disk, so nothing was lost — but a caller was left writing a
  loop with one iteration per gap, around exactly the multi-hour operation resumability was
  meant to make unnecessary, with no way to know how many iterations were coming. A fetch now
  attempts every date, collects the ones PRISM has no grid for, and raises `IncompleteFetch`
  once at the end carrying `stored` and `missing`. One call, one catch, and nothing left to
  retry.

  Three things this deliberately keeps. It still **raises**: gap tolerance and imputation are
  the caller's job, and a destination with holes should only be reachable through code that
  visibly caught something. "Keep going" means past *this grid does not exist*, not past *the
  network fell over* — a `TransientError` still aborts on the spot, or an outage on day three
  of a 16,000-day backfill would report the remaining 15,997 as absent from PRISM's record,
  which is false and expensive. And it is **one type for every fetch**, single-date included:
  a caller that had to know how many dates it asked for before it could read the failure
  would be branching on shape again, and that branch lands in the repair pass that re-fetches
  one revised day — the same argument, and the same landing place, as promoting per-date
  provenance for one date as for many.

  `IncompleteFetch` subclasses `GridUnavailable` rather than `PermanentError` directly. It is
  a requested grid being unavailable, only plural, so an existing `except GridUnavailable`
  keeps working while a caller that means to read `missing` catches it precisely.
- **`AlreadyPresentWarning` fires on "everything is already here", not "nothing was
  downloaded".** *(2026-09-02.)* Those were the same condition until a gap stopped ending the
  range. Re-running a range whose gap is still a gap downloads nothing while one grid is
  genuinely absent, so the old trigger would have said every requested grid was present in
  the same breath as the exception said one was not.
- **The synthetic fixture builders are published as `prism_climate.testing`.**
  *(2026-09-02.)* `tests/fixtures.py` shipped in the sdist but was never importable from an
  installed copy, so a downstream project testing against this library had two options: fake
  at its own seam, which drifts from the real `Destination` with nothing noticing, or commit a
  real PRISM grid, which the fixtures rule forbids. Encoding PRISM's package layout correctly
  is real work and it is this library's knowledge; publishing it removes both bad options and
  removes the temptation to commit real data.

  It also serves `gddkit`, which tests against this library's *output* rather than its input —
  hence `build_dataarray` alongside the package builders. That one is built by running
  synthetic packages through the real decoder rather than assembling an array by hand, so it
  cannot disagree with what a fetch produces. If it could, every downstream test would be
  written against a shape the library never emits, which is worse than having no builder.

  Two signature decisions were taken **before** publication, because they are the only part
  expensive to change afterwards: `res="800m"` rather than the filename token `res_token="30s"`,
  matching how the rest of the API speaks; and a small `GridZip` object rather than a bare
  `tuple[bytes, str]`, so it can gain a field without breaking callers who unpacked two values.
  Validation, stranger-facing docstrings and tests of each builder parameter are deliberately
  deferred and written down as such (`docs/todo.md`) — adding them later breaks nobody.
- **`py.typed` ships.** *(2026-09-02.)* Without the PEP 561 marker a consumer's type checker
  treats every import from this package as `Any`, so `mypy --strict` passing here does nothing
  for anyone downstream. It also made accepting `datetime.date` pointless: the whole reason for
  taking a `date` is that a wrong date fails at type-check time, which needs the checker to see
  the signature. The marker also puts `testing.py` under `mypy --strict`, which immediately
  found an unannotated `rasterio` return.
- **The contract is a generic core plus provenance that travels.** *(2026-09-02.)* Two
  attributes are the core a consumer must *read* to interpret the numbers — `units` and the
  day definition — plus the time axis, which is structural. `_normalize.CONTRACT_CORE`
  is the single list, and `to_dataarray` raises rather than ship an array without them.
  Everything else is source-specific provenance: carried into a consumer's output, never
  interpreted by it. The split matters because `gddkit` is intended eventually to take
  temperature from more than one source, and because it settles what a consumer does when a
  `prism_*` field is absent — nothing, so a metadata outage at fetch cannot block an analysis
  later.
- **The day definition is stamped under a neutral name as well.** *(2026-09-08.)* This supersedes
  the last sentence of the entry above, which said the names were unchanged and called the
  `prism_` prefix historical rather than a signal. The prefix turned out to be a signal
  to anyone writing against the array: a consumer reading only `prism_day_definition` is writing
  source-specific code, which is exactly what the generic core exists to avoid. So
  `to_dataarray` now stamps `day_definition` beside it from the same constant, both are in
  `CONTRACT_CORE`, and both are in `_SHARED_ATTRS` so a cube and a `Dataset` carry the pair the
  way a single grid does. `prism_day_definition` is kept and not deprecated — removing a name
  callers already read buys nothing.
- **A field that is not on every grid is left off the cube, with a warning.** *(2026-09-08.)*
  A fetch that cannot reach PRISM's metadata service stores the grid and leaves the version fields
  absent — deliberate, warned about, and in the contract as "these three may be absent". A later
  fetch into the same destination while the service is up stores them, and the destination then
  holds grids that disagree about which fields they carry.

  Such a destination could not be read **at all**: `xr.concat` refuses a coordinate that is not on
  every member, so the read failed with `ValueError: coordinate 'prism_release_date' not present in
  all datasets` — a message naming nothing a caller could act on — and none of the destination came
  back, not even the dates that were fine.

  `_provenance_every_grid_carries` now promotes only the fields present on all of them and warns,
  as `ProvenanceWarning`, naming the dates that lack each and pointing at `release_info`. This is
  the contract's own rule one level up: where the cube cannot say a field for every date, it does
  not claim it for any. The dropped field comes off the attributes too — leaving it there would be
  worse than the error it replaces, because the cube would then carry one grid's release date as a
  single value describing every date, the exact collision the per-date promotion exists to prevent.
  The three version fields are recorded or omitted together by a fetch, so the warning groups
  fields by which dates are missing them and says it once.

  **The alternative was filling the gaps.** A `None` per missing date invents an "unknown" the
  contract does not have, and turns `prism_grid_count` from an integer coordinate into an object
  one. Refusing with a better message was the other option, and it leaves a caller holding a
  destination whose temperature data is fine and unreadable because a release date is missing.
  Nothing is lost by dropping: the manifest keeps the per-grid values and `release_info` reports
  them.
- **`geometry=None` keeps the grid as PRISM serves it.** *(2026-09-08.)* Building an archive of
  whole grids used to mean passing a bounding box drawn around the country: a number the caller has
  to look up, that trims the archive at an edge if it is slightly wrong, and whose failure surfaces
  much later as a missing cell in some unrelated analysis. `None` says it instead.

  `geometry` stays a required keyword with no default, so `None` is something a caller says rather
  than something they drift into by forgetting the most consequential argument a fetch takes. The
  manifest stores a null geometry, `Store.geometry` and `Destination.geometry` return `None`, and
  `_decode_crop_store` skips both the clip **and** the re-encode — so the stored `.tif` is the file
  PRISM sent, and `content_sha256` describes the bytes on disk as well as the download, which it
  cannot do for a cropped destination. Measured at 647 ms a grid stored against a national box and
  441 ms as served, with identical bytes on disk: a third of the local work was a clip that could
  not remove a cell followed by rewriting what it had not changed.

  Three consequences on the read side, each one a thing that has no answer without an extent:
  `_check_within_extent` is skipped, since there is nothing to be wider than; `mask=` without
  `geometry=` raises rather than returning an unmasked array; and `buffer=` at fetch is refused,
  since a margin around nothing would leave a caller believing they had widened something.

  **Not a named constant holding the national bounding box**, which was the other shape the report
  offered. That still runs the clip, and it can still trim an edge if PRISM's extent ever differs
  from the number. Not clipping beats clipping to a figure we hope is right.
- **A read can ask for part of a destination, and refuses a date that is not there.**
  *(2026-09-08.)* `dates=` / `start=` / `end=` on `to_dataarray`, `to_dataset` and
  `extract_points` filter the stored keys inside `_element_keys`, before any grid is opened, so
  reading a week out of a five-year destination costs a week. The rules are `_resolve_dates`, the
  same helper a fetch uses, wrapped by `_optional_dates` so that passing nothing means the whole
  destination — which is what every caller did before there was anything to pass, and why nothing
  existing changes.

  `Destination.dates()` lists what a destination holds, as PRISM's own tokens, from the manifest.
  `release_info()` already carried the dates, but it is named for release metadata and returns five
  fields per grid where one list was wanted. Without an element it unions every variable, since a
  fetch stores each variable as its own download and one can land where another failed. An element
  that is not there gives an empty list rather than raising: asking what is here is a question,
  where reading it is a request.

  **A date the destination does not hold raises `DateNotStored`**, for a list and for a range
  alike. Two rules would be worse than either. The alternative — return the dates that are there —
  hands back a wrong answer that looks like a right one, and a sum accumulated over 149 days when
  150 were asked for is quietly short with nothing in the caller's code to show it. The escape
  hatch is explicit and exists because `dates()` shipped alongside: filter your own list against it
  and the intersection is what you asked for. Strict is also the reversible choice — loosening
  later breaks nobody, tightening later breaks everyone who came to rely on the silence.
- **A point series costs one grid, not the archive.** *(2026-09-08.)* `Destination.extract_points`
  used to build the whole cube and sample it, so pulling nine cells out of a national archive
  decoded gigabytes to hand back a few hundred numbers. It now decodes one grid, samples it, keeps
  the row, and drops the grid — the order reversed, which is safe because sampling and joining
  commute. Measured across 10, 20 and 40 dates the peak moved 1.81 to 2.07 MB while the archive
  went 4.9 to 19.6 MB: a constant, not a share.

  The constant is several times one grid because opening a stored grid holds the zip member's
  bytes, the masked read, and the float32 cast at once. That is the decoder's cost, not the loop's.

  **One thing had to be undone by hand.** Sampling reads the grid's CRS through `rioxarray`'s
  `.rio` accessor, and xarray caches an accessor on the array it was used on. The accessor holds
  the array and the array holds the accessor, so a sampled grid sits in a reference cycle: `del`
  does not free it and it waits for the cyclic collector, which runs on counts of Python objects
  that a grid barely moves — its pixels are one buffer. Left alone, the loop retained about twelve
  grids rather than one. `_release` clears the cache to break the cycle, guarded, because `_cache`
  is xarray's own attribute rather than part of its interface.

  **Both read paths now share `Destination._element_keys`**, which sorts the stored keys and holds
  the two refusals every read shares: no grids for that variable, and grids spanning more than one
  resolution. A point series used to reach those only by being built out of the cube, and stopped
  doing so when it stopped building one.
- **Reading a destination costs the cube once, not five times over.** *(2026-09-08.)* Joining the
  stored grids used to hold four full copies of the data at the same moment: the list of decoded
  grids, a *deep* copy of each one — `DataArray.copy()` defaults to deep in xarray, which was not
  intended — the array `xr.concat` allocates, and one more from a final `sortby("time")`. Measured
  peak was about **5x** the array handed back, which is why an 8 GB destination wanted 16 GB of
  memory to read.

  `assemble_cube` allocates the result once and writes each decoded grid into its slot, dropping
  the grid before the next is pulled, so the peak is the result plus one grid — measured at
  **1.1x**. `Destination._load_element` sorts its keys by the date each token parses to, which
  removes the need to sort the cube afterwards and, as a side effect, gets a destination holding
  both monthly and daily grids in the right order; sorting by raw token puts a shorter token before
  a longer one that starts the same way.

  `stack_time` keeps its signature and its callers, with the copy made shallow. It is still what
  `assemble_cube` falls back to when preallocation cannot serve: grids fetched into one destination
  with different buffers differ in extent, and preallocation needs one shape. The answer is
  identical on either path and the tests assert that outright.

  Nothing about the API changed, deliberately — a consumer gets the cheaper read without adopting
  anything.
- **The premise under this was false, and is corrected rather than rebuilt on.**
  *(2026-09-02.)* Both the requirements clause and the decision above spoke of "gaps in
  PRISM's record". There are none — `probe_record_completeness.py` enumerated every date of
  six years for `tmax` and of 1981 for all seven elements, and every one is served
  (findings.md §7). So collecting absences across a range is still useful, but for different
  reasons than it was built for: a date not published yet, a request built wrong, or a fault
  in the file tree. Two of those three are closer to transient than permanent, which is the
  opposite of how `GridUnavailable` is classified. Settled 2026-09-02: the name stays, and it
  stays permanent, because the cases are indistinguishable where it is raised. Whether a
  systematically wrong request deserves its own error type is open — `todo.md`.
- **A range is capped at what PRISM has published; a run of absences stops the fetch.**
  *(2026-09-02.)* Both follow from there being no gaps, and both fix behaviour that was
  wrong once that premise went.

  Nothing rejected an unpublished date, and PRISM runs about a day behind — so
  `fetch(start=..., end=today)`, which is the natural thing to write, hit a `404` on today's
  grid, collected it as missing, and raised. **Every run.** A nightly job would take an
  exception every night for an entirely normal condition, which teaches whoever maintains it
  to catch and ignore `IncompleteFetch` — and then a real fault goes with it. A date that is
  not published *yet* is early, not missing. `fetch` now asks how far PRISM has got, drops
  the dates beyond it, and warns (`NotYetPublishedWarning`) rather than raising.

  The check costs one metadata call, and only when the request reaches today or beyond: the
  record behind today is complete, so there is nothing to cap and no reason to ask. It is
  best-effort like every other metadata read — if the service will not answer, the dates are
  attempted and an absence is reported as before.

  At the other end, the remaining ways to get a mid-range `404` are a request built wrong or
  a fault in the tree or mirror. Both are systematic: every date fails. Collecting them meant
  attempting all 16,000 before saying so, where aborting at the first would have said it
  immediately — so #14 made that case worse. After five consecutive absences the fetch stops
  and says it looks like a fault. Isolated absences are still collected across the range,
  which is what that behaviour is actually for; the counter resets on every success.
- **`dataset` is validated like every other path parameter.** *(2026-09-02.)* It was the only
  one that was not. Element, region, resolution and date each raise their own typed error before
  a request is built; `dataset` went straight into the URL, so a typo came back as a `404` —
  indistinguishable from a fault in PRISM's file tree, and repeated once per date across a range.
  This library fetches `an` and refuses `lt`, which requirements §2 twice says we want and never
  want respectively. `lt` was briefly accepted here on the reasoning that refusing a valid
  segment made the library narrower than the data — which ignored the decision already on
  record, and would have meant an untested path failing as a 404 per date, since `lt` is 800m
  monthly only and most combinations of it are not served.
  This narrows what a `404` can mean: with every parameter checked, a request that reaches the
  tree is well-formed, so an absence is a fault rather than a caller mistake.
- **Each failure says what happened, rather than borrowing `GridUnavailable`.**
  *(2026-09-02.)* Six places raised it. Two are the real thing — we asked PRISM's server for a
  file and it said no. The other four borrowed the name, and the borrowing had a practical cost:
  `except GridUnavailable` around a *read* also caught "this destination holds no `tmax`", which
  is a mistake in the caller's own code and never touches PRISM.

  - `ElementNotStored` — the destination does not hold that variable. A `PermanentError`, and
    deliberately **not** under `GridUnavailable`, so a guard against fetch problems no longer
    swallows a local typo. The message lists what the destination does hold.
  - `DateNotYetPublished` — every date asked for is unpublished, so there was nothing to fetch.
    Partial ranges are still capped with a warning; this is the case where nothing is left.
  - `ProvisionalCutoffUnavailable` — the metadata service could not say which dates have
    finished the revision climb. A metadata result, not a missing file. Still swallowed by the
    best-effort cutoff lookup, so a fetch whose download works is unaffected.
  - `FileTreeUnavailable` — a run of unserved dates, which with no gaps in the record means the
    tree was restructured, the mirror is down, or the request names a combination PRISM does not
    serve. This one **does** subclass `GridUnavailable`: it is a fetch failing to get grids, only
    a worse one, so an existing guard around a fetch keeps working.

  What is left on `GridUnavailable` itself is the two transport raises. That is a breaking change
  for anyone catching it around `provisional_boundary` or a read, which 0.x permits and the
  changelog records.
- **An absence is retried, and confirmed against the other copy, before it is believed.**
  *(2026-09-02. This reverses two earlier choices — say so and say why.)*

  A `550`/`404` used to be terminal on the first answer, and an FTP `550` deliberately did not
  fall through to the mirror: "a missing grid is a fact, and falling through would mask it".
  Both rested on the same premise — that the server saying no means PRISM has no such grid.
  It does not. The record has no gaps (findings §7), every request parameter is validated before
  a request goes out, and unpublished dates are capped off. What is left is a race: the metadata
  service and the file tree briefly disagreeing, a mirror copy lagging, a file out mid-reprocess.
  Those clear in seconds, and none of them were being given a second chance.

  So both transports now retry an absence with the same backoff they use for a timeout, and an
  FTP absence falls through to the mirror — two copies of one tree can disagree while either is
  mid-update, so an absence is not established until both have been asked. Nothing is masked:
  the failure still surfaces as `GridUnavailable`, it just takes more to establish it.

  The cost is time on a file that genuinely is not served: both transports, retried. Bounded by
  the consecutive-absence guard, which stops a fetch after five in a row.
- **Version status splits along the network boundary: one offline reader, one online check.** The
  manifest already records each grid's release date and grid count at fetch, so reporting the version
  status of stored grids needs no network. `Destination.release_info()` reads it straight from the
  manifest — one `ReleaseInfo` per stored grid (element, date, release date, grid count, and a
  `provisional` flag derived from the stored count; all `None` when the metadata service was down at
  fetch). Only comparing against PRISM's *current* state needs the network, and that is the sole job
  of `Destination.check_updates()`, which pings `releaseDate` once per element and returns the stored
  grids PRISM has re-released. So "what version do I hold?" is offline and always available (§5's
  "opening a destination touches no network"), and "is there a newer one?" is the one paid call.
  Two earlier methods fold away: `stale_grids` is `check_updates` (kept, renamed for the action), and
  `provisional_grids` becomes the filter `[r for r in nm.release_info() if r.provisional]`, since
  `provisional` now rides on every offline record. (The grid count is not read from the grid file —
  the package's `PRISM_DATASET_RELEASE_NUMBER` is an unreliable, sometimes-absent counter, findings
  §0/§4 — it comes from the metadata service at fetch and is stored, which is why the offline reader
  can report it.) An earlier build had `release_info` itself hit the network to report live values
  already sitting in the manifest; this removes that redundancy (F4/§5).
- **`extract_points` honours the §3 shapes** — `(time,)` for one point, `(time, point)` for several.
- **A non-404 4xx maps to `PermanentError`**, not `TransientError`.
- **`fetch_datetime` is per-date, not shared.** It varies per grid (each is retrieved at its own
  time), so it travels with the per-date provenance, not as a single `Dataset`-level attribute — a
  small divergence from this section's earlier "shared facts" list.

---

## 8. Build order

Inside-out, from requirements §11, each module landing with its tests behind the step where we agree
on the list of tests before writing them:

1. **`_endpoints`** — pure, cheap, no downloads; pins the FTP path and URL shapes first.
2. **`_fetch` + `_store`** — the FTP grid transport and the destination directory, with the HTTP
   `releaseDate`/`gridCount` version logic early (the metadata is cheap, no big downloads).
3. **`_package`** — unzip and parse, against synthetic fixtures.
4. **`_normalize`** — the contract in code; where the output-shape decision lands.
5. **`_subset`** — crop-to-extent, polygon mask, point extraction.
6. **`test_day_boundary`** — the format check, once the decode path exists.

The public API in `__init__` is assembled as the modules land. A minimal, tested `0.1.0` — enough of
this path to fetch, decode, and store one grid correctly — is what claims the name; the fuller surface
follows.
