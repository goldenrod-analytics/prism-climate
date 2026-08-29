# prism-climate — Requirements

**Status:** Draft for review (Tim). The authoritative, standalone statement of what the library must do, grounded in the verified PRISM web service documentation.
**Author:** Melanie, with Claude Code.
**Date:** 2026-08-27.

**Source documents and precedence** (when they disagree, higher wins):
1. The **live PRISM web service** at `services.nacse.org` — verify empirically where noted.
2. **PRISM *Gridded Dataset Downloads via Web Service*** PDF (rev. 26 Mar 2025) — the service now
   in effect after the 1 Oct 2025 migration. PRISM's own website prose is sometimes stale; trust the service doc over
   the website.

Two companion docs own things this document does **not** re-derive: `docs/context/packaging-handoff.md`
(build backend, `pyproject.toml`, Trusted Publishing, CI, and generalized release policy — its concrete decisions appear in the packaging and build-sequence sections, §10–11) and `distribution-options.md` (in Goldenrod Google Drive).

> **Note on this doc's job.** This is the **authoritative** statement of *what must be true* of the
> library, grounded in the verified web-service facts. It carries the still-open DECISIONs forward
> without resolving them: on anything marked DECISION or TODO, **stop and ask** — don't pick a
> default. The follow-up **design spec** (`docs/design.md`) will say *how*.

---

## 1. Purpose

`prism-climate` is an unofficial Python client for PRISM gridded climate data (Oregon State /
NACSE). It fetches, caches, and normalizes PRISM grids into a documented `xarray` form with
provenance sufficient to reproduce a result later, plus basic local spatial subsetting. It knows
everything true about PRISM and nothing about any particular downstream science or use case.

It is the **producer** half of a two-package system in development by Goldenrod Analytics. Its sibling `gddkit` (growing-degree-day
math, source-agnostic) is the **consumer**. The packages never import each other; they are coupled
only through the data contract in §3. **This package must never compute degree days.**

**Why it exists / why publish it.** There is no maintained Python client for PRISM. The mature
client is the rOpenSci R package `prism`, and as of late 2025 it had not been updated for the
October 2025 format migration — it still expects the `.bil` files PRISM no longer serves by
default. The gap is "nothing current in any language," which is the strategic case for publishing.

**General-purpose, not single-consumer.** The library is written for any PRISM user, so it stays
agnostic to *why* a grid, date range, or normal is fetched (the non-goals, §8). All downstream science stays
application-side — forecasting, ensembling, detrending, domain-specific modeling.

---

## 2. PRISM web service — verified facts

These pin down the requirements; they are not design choices. Verified against the web-service PDF
(26 Mar 2025) and the live `services.nacse.org` examples.

**Data endpoint (one grid per request):**
```
https://services.nacse.org/prism/data/get/<region>/<res>/<element>/<date>[?format=nc|asc|bil]
```
- `<element>`: `ppt`, `tmin`, `tmax`, `tmean`, `tdmean`, `vpdmin`, `vpdmax`.
- `<region>`: `us`, `hi`, `ak`, `pr` — **only `us` (CONUS) is implemented** today.
- `<res>`: `4km`, `800m`, `400m` — **`400m` not yet implemented**.
- `<date>`: `YYYYMMDD` daily (1981-01-01 → present), `YYYYMM` monthly (1895-01 →), `YYYY` annual
  (1895 →). **Daily starts 1981**; monthly/annual reach back to 1895.
- **Default delivery is a COG (Cloud-Optimized GeoTIFF) grid package `.zip`.** `?format=` can
  substitute `nc` (netCDF), `asc` (ASCII grid), `bil` (BIL). We want the default COG package.
- `/lt` suffix requests the long-term (LT) 800m monthly dataset instead of the default all-networks
  (AN) dataset. **We want AN** — do not append `/lt`.

**Response shape.** A request returns a **zip archive, not a raster**. The filename comes back in
the **`Content-Disposition` header**, not the URL — the client must read the header, not derive a
name from the request. Naming scheme: `prism_<variable>_<region>_<resolution>_<time_period>.zip`,
where resolution in the *filename* appears as `15s`/`30s`/`25m` (= 400m/800m/4km) — **different
tokens** from the `4km`/`800m` used in the request path.

**Grid-package contents** (inside the `.zip`) — **do not discard the ancillary files**; `.info.txt`
and `.stn.csv` are the strongest evidence of which model run produced a grid:

| File | Contents | Keep |
| --- | --- | --- |
| `.tif` | the COG raster | yes |
| `.info.txt` | internal PRISM parameters, incl. `PRISM_DATASET_TYPE` (a compound token, e.g. `an91/r2112` — **not** a bare `AN`/`LT` flag; verified 2026-08-27, probes/findings.md §0) | yes — provenance |
| `.stn.csv` | stations that fed this model run | yes — provenance |
| `.xml` | FGDC metadata | yes |
| `.prj` | projection | yes |
| `.stx`, `.tif.aux.xml` | grid statistics for GIS software | optional |

**Version signal (using it is not optional).** PRISM releases **8 versions of a daily grid over a
~6-month window** (monthly grids: 7), then the grid stabilizes. PRISM states the schedule in every
grid's `.xml`: a first version the day after the data date (D+1), a second four days later (D+5),
and the rest at roughly the middle of each of the following six months (monthly grids skip the D+5
step, hence 7). Even so, a *later reprocess can still move a nominally stable grid* — see the
provisional rule below. The Oct 2025 migration **removed the stability token**
(early/provisional/stable) from filenames; the same filename now maps to different bytes at
different times with nothing in the name to say so. Two services are the replacement signal
(verified live 2026-08-27, probes/findings.md §4):
- **Release Date** — `…/get/releaseDate/<region>/<res>/<element>/<date>[/<date2>][?json=true]`.
  Returns five fields per date — *data date, release date, element, grid count, data URL* — as
  **space-delimited plain text**, one record per line, or as JSON when `?json=true` is appended. The
  JSON is a **positional array**, not an object with named fields. A second date makes it a **range**
  (one call covers a whole season — use this). It returns a populated row for **old dates too** (a
  2010 date came back with a row, its release date a bulk-reprocess timestamp) — the earlier "empty
  before April 2014" claim was wrong. A range whose end runs past the newest available date is
  **refused, not truncated**: the body names the last valid day, so the newest available date (a
  ~1-day publication lag) is discoverable and a range must be capped to it.
- **Grid Count** — `…/get/gridCount/<region>/<element>/<date>`. Returns a single integer 1–8. The
  path has **no `<res>` segment** — the update number is identical across resolutions. **This
  service is the authoritative update number**: it returned 8 for every stable grid probed across
  2024–2025, and it matched the version numbers 1 and 2 on freshly-released provisional grids. **Do
  not** read the update number from the package's `PRISM_DATASET_RELEASE_NUMBER` field instead — that
  field agrees with the service on current-code (16.2) grids but drifts on older vintages (it read 9
  on one 2024 grid and is absent from others), so the two are not interchangeable.

**What "provisional" means — established (probes/findings.md §4).** Before the migration, PRISM's
filenames carried an explicit `early` / `provisional` / `stable` token; the Oct 2025 migration
removed it. But the schedule behind that token is not secret — PRISM states it in every grid's
`.xml` (quoted above): 8 daily versions (7 monthly) released over a ~6-month window. **The grid
count is that version number**, so the rule is simply:

- A grid is **provisional** while its grid count is below the maximum (8 daily / 7 monthly) — still
  on the version climb, inside the revision window, and subject to change.
- A grid is **stable** once the grid count reaches the maximum.

The library exposes the boundary as a **queried date, not a hardcoded window**: the
stable/provisional cutoff is the newest data date currently at the maximum count. A releaseDate walk
on 2026-08-27 put that cutoff at 2026-01-31 — about seven months back. That confirms PRISM's
schedule but shows its "six-month" figure is approximate: the count reached its maximum nearer seven
months, and the grids six months old were still at count 7. So **hardcoding six months would
misclassify grids near the boundary** — query the service for the cutoff instead. (This is what the
`provisional_boundary` call in the version-awareness requirement, F4, returns.)

Two cautions the schedule prose alone would miss, both confirmed live:
- **A stable grid can still be re-released.** The release date advances daily on recent grids, and
  it is re-stamped even on matured grids when PRISM reprocesses in bulk (the 2010 and 2020 grids
  share a Dec-2024 release; the Jan-2026 grids share a Jul-2026 one). So *stable* means "off the
  version climb," not "frozen." Cache staleness is therefore decided by comparing the stored release
  date against the live one — never by the grid count alone.
- **The count comes from the service, not the package.** The package's `PRISM_DATASET_RELEASE_NUMBER`
  agrees with the service on current-code (16.2) grids but drifts on older vintages, so it is not a
  substitute (see the Grid Count bullet above).

**Rate limits — a hard architectural constraint.** Download activity is
continuously monitored. **If a file is downloaded twice in one Pacific-time calendar day, no further
downloads of that file are allowed until the count resets at the next Pacific midnight.** (Verified
2026-08-27, probes/findings.md §2 — the refusal message reads "more than twice in one day (Pacific
local time)"; this is a Pacific *calendar day*, not a rolling 24-hour window.) Repeated excessive activity may cause **IP address blocking**. PRISM's own sample script
sleeps **2 s** between requests; treat that as a floor. This makes caching **mandatory**: a cache
miss doesn't cost latency, it costs the ability to fetch that grid at all for the rest of the day.

**How a refusal looks on the wire (verified 2026-08-27, probes/findings.md §2).** A rate-limit
refusal comes back as **HTTP 200** with `Content-Type: application/octet-stream` — a success status
and a real content type. The tell is the `Content-Disposition` filename, which is
`<gridname>_error_msg_<N>.txt` (a `.txt`) instead of the `.zip` a grid returns, and the body is a
short plain-text warning. **So a 200 is not proof of a grid — the client must check that the payload
is actually a zip before accepting it,** and must raise a distinct, non-retryable error on a refusal
(§6). Still open: whether a *failed* attempt itself counts toward the two-per-day cap (see the
open-decisions list, §9) — do not test this deliberately, since repeated offenses risk a block.

**Units — per variable.** PRISM's map graphics show °F and inches, but the served data are metric.
Units are a **known fact of the element**, not something to read off a graphic or guess from values;
set them explicitly per variable (the data contract, §3) and **never infer**. Raise on an unrecognized element rather
than defaulting.

| Element(s) | Quantity | Units |
| --- | --- | --- |
| `ppt` | precipitation | mm |
| `tmin`, `tmax`, `tmean`, `tdmean` | air / dewpoint temperature | °C |
| `vpdmin`, `vpdmax` | vapor pressure deficit | hPa |
| `soltotal`, `solclear`, `solslope` *(normals only)* | solar radiation | MJ m⁻² day⁻¹ — verified 2026-08-27 (probes/findings.md §3) |
| `soltrans` *(normals only)* | atmospheric (mean effective cloud) transmittance | unitless (0–1); the PRISM unit field reads `none` — verified 2026-08-27 (probes/findings.md §3) |

The four solar variables exist **only** as normals (F8), and **only at 800m** — they are not offered
at 4km. Their units, the least-documented of the set, were read from live normals downloads on
2026-08-27 and match the values above (probes/findings.md §3).

**Day boundary — established.** A PRISM "day" is the 24 hours **ending at 12Z on the labeled date**,
not local midnight (~5–6 AM Mountain). Established empirically against station observations, not
inferred from docs (verified 2026-08-27; probes/findings.md §1). PRISM's own package `.xml` states
the same convention in words — *"A day is defined as 1200 UTC-1200 UTC and labeled as the ending
day"* (probes/findings.md §4) — so the station finding and PRISM's metadata agree. Because that
window ends in the local pre-dawn, a grid dated D is drawn almost entirely from the **previous local
calendar day's** weather — a one-day offset that can silently shift a GDD accumulation, so tmin/tmax
must be attributed with this in mind.

**30-year normals** (current period 1991–2020) are a **supported product** (F8), delivered as the
same COG grid-package `.zip`, but reached and keyed differently from the time-series data (verified
2026-08-27, probes/findings.md §3):
- **Not on the web service — FTP/HTTPS only.** Normals are **not** available through the `/data/get/`
  web service. (The retired v1 service had a `/data/public/normals/` path; the Oct 2025 migration
  removed it, and the current web-service doc says outright that normals are FTP/website only.) They
  come from PRISM's anonymous FTP at `prism.oregonstate.edu`, mirrored over HTTPS at
  `data.prism.oregonstate.edu` — a static file server, so a plain HTTPS GET works with no FTP client.
  Path: `…/normals/<region>/<res>/<variable>/<timestep>/prism_<var>_<region>_<resToken>_<period>_avg_30y.zip`.
  This mirror has **no twice-per-day rate limit** (that limit belongs to the web service), but the
  fetch discipline still applies — pace, identify, serial (§6).
- **A larger variable set** — the seven standard variables **plus four solar variables**
  (`soltotal`, `solslope`, `solclear`, `soltrans`) that exist *only* as normals, for region `us`, and
  **only at 800m** (the solar variables are not offered at 4km).
- **Keyed by a 2020 placeholder year, at daily or monthly timestep.** The period token uses 2020 as a
  stand-in year: daily `2020MMDD`, monthly `2020MM`, annual `2020`. Timesteps are **daily and monthly**
  only — there is no `annual` directory; the annual normal is the bare-year file inside the `monthly/`
  directory. (Corrects the earlier "keyed by month or day, not a calendar date.")
- **Static within a vintage, but occasionally re-released.** Normals carry no grid count, no release
  number, and no releaseDate entry, so the provisional/stable machinery does not apply and a cached
  normal never needs a network staleness check. They are not frozen forever, though: PRISM re-cuts the
  whole product occasionally (the 2024 temperature normals *superseded* a December 2022 release).
  Provenance records the vintage the package declares (§3); the library does not synthesize a version
  or poll for one.

**Normals grid-package contents** — the same COG grid package as the time-series data (verified
2026-08-27, probes/findings.md §3), with two differences that matter for provenance:

| File | Contents | Keep |
| --- | --- | --- |
| `.tif` | the COG raster (30-year normal) | yes |
| `.info.txt` | internal PRISM parameters, incl. `PRISM_DATASET_VERSION` (the normals vintage). **The 1991–2020 period is *not* a plain field here** — read it from the `.xml` | yes — provenance |
| `.stn.csv` | station list (no per-station values) — **present only on the *monthly* normal; absent from daily and annual** | yes, on monthly |
| `.xml` | FGDC metadata — carries the period (`<timeperd>`) and units | yes |
| `.prj` | projection | yes |
| `.stx`, `.tif.aux.xml` | grid statistics for GIS software | optional |

---

## 3. The data contract with `gddkit` (the coupling — do not drift)

The entire interface between the two packages. Write it into **both** READMEs verbatim so it is
authoritative in both places.

- **Type:** `xarray.DataArray`. Dims `(time, y, x)` for grids; `(time,)` for extracted points.
- **`units` attr required**, CF (Climate and Forecast conventions) spelling (`degC`; `mm` for ppt). `gddkit` **raises** on missing or
  mismatched units — that only works if this side always sets it.
- **Missing data as `NaN`** in the output — no sentinel value, no fill, no interpolation. (PRISM's
  source COGs declare their own nodata as `-9999`, verified on every probed grid via the
  `.tif.aux.xml` NoDataValue — probes/findings.md §0. The library reads that value from the raster
  and converts it to `NaN`, rather than hardcoding the sentinel.)
- **Coordinates carry CRS** (`rioxarray` conventions).
- **Every output stays three-dimensional `(time, y, x)`** (or `(time,)` for a point). Any higher-dimensional assembly —
  ensembles, multi-year scenario stacks, or any modeling dimension — is the caller's job; the
  library never adds a fourth dimension.

**Provenance attrs — the reason this package is worth using.** Two invisible sources of drift make a
result irreproducible: PRISM re-modeling grids, and the library version changing. Every output array
carries enough to diagnose both:

| attr | value |
| --- | --- |
| `units` | `"degC"` |
| `prism_element` | `"tmin"` |
| `prism_region` | `"us"` |
| `prism_resolution` | `"800m"` |
| `prism_release_date` | from the releaseDate service |
| `prism_grid_count` | update number 1–8 from the **gridCount service** (not the package's `PRISM_DATASET_RELEASE_NUMBER`, which is a different counter — §2). The library keeps PRISM's own term `grid_count` rather than renaming it to `version`, so a user can follow PRISM's docs; the docstring carries the 1–8 gloss. |
| `prism_provisional_cutoff` | the stable/provisional boundary date used to classify this grid (§2) — the newest data date already stable when it was fetched. Stored so a `provisional` flag stays re-evaluable: without it, a stored flag can't later be told apart from "the cutoff simply hadn't reached this date yet." |
| `prism_dataset_type` | the `PRISM_DATASET_TYPE` token from `.info.txt`, stored **verbatim** (e.g. `"an91/r2112"`) — a compound identifier, not an `AN`/`LT` flag (§2). Derive AN-vs-LT from its prefix if needed. |
| `prism_day_definition` | `"24h ending 1200Z on the labeled date"` — verified 2026-08-27 (probes/findings.md §1) |
| `fetch_datetime` | UTC, when the client retrieved it |
| `content_sha256` | hash of the `.tif` as downloaded |
| `prism_climate_version` | package version |

`gddkit` passes these through to its own output, so an accumulated-GDD raster stays traceable to the
exact grids that produced it. That property is the point; protect it.

**The normals case (F8).** A 30-year normal is not a dated model run, so the two attrs that track
PRISM's re-modeling do not apply. For normals, replace `prism_release_date` and `prism_grid_count`
with the two below; every other attr keeps its meaning. Note `prism_dataset_type` is **not** the bare
`"normals"` — the `PRISM_DATASET_TYPE` token is compound and varies by product (e.g.
`"an91/r2207h, normals/9120.b"` for the temperature normals, `"an81/r2103h"` for the older solar
normals, which carry *no* `normals` segment at all). Store it verbatim as in the time-series case; do
**not** rely on it to detect a normal — the reliable markers are the `_avg_30y` filename and the
`/normals/` path (probes/findings.md §3).

| attr | value |
| --- | --- |
| `prism_normals_period` | the 30-year period, e.g. `"1991-2020"` — read from the `.xml` `<timeperd>` (there is no plain `.info.txt` period field) |
| `prism_normals_version` | the normals vintage, read from the package's `PRISM_DATASET_VERSION` (e.g. `"M5"` for the 2024 temperature normals, `"M3"` for the 2021 solar normals) |

**Boundary note:** `gddkit` leaves the day-boundary definition to its caller — it accepts whatever daily
tmin/tmax it's given. So PRISM's 12Z day definition — now established (the verified-facts section, §2)
— is *this library's* to carry and stamp, not `gddkit`'s.

---

## 4. Functional requirements

**F1 — Fetch one grid.** Given element, resolution, date, region → retrieve the COG grid package for
one day/month/year. Read the filename from the `Content-Disposition` header.

**F2 — Fetch a date range or a date list.** Given an element and either a contiguous date range or
an explicit list of dates → retrieve every grid in it, sequentially and politely paced (the
fetch-discipline rules, §6), and **resumable** so a long fetch survives interruption without
restarting. Accepting a list, not only a contiguous range, matters for a scattered backfill — a
handful of specific dates that a range would force to fetch everything in between.

**F3 — Decode to the contract.** Unzip → read the COG into an `xarray.DataArray` with correct
CRS/coords/`NaN`, set `units`, parse `.info.txt` (for `PRISM_DATASET_TYPE`) and `.stn.csv`, and
stamp all provenance attrs (the data contract, §3). Stack a range into a `(time, y, x)` cube along `time`.

**F4 — Version awareness.** Expose each grid's release date, grid count (1–8), and whether it is
provisional or stable (per the version-signal definition in the verified-facts section, §2). Support checking a cached grid's version against
the live service **without downloading the grid** — that is exactly what the releaseDate service
(with ranges) is for — so a consumer can decide when to re-fetch. Also expose the current
**stable/provisional boundary** directly: a call that returns the cutoff data date, so a consumer can
ask PRISM where the boundary sits today instead of hardcoding a six-month window of its own. The
boundary is a moving cutoff (§2) and is only as firm as the definition it rests on. Because the
cutoff moves, the boundary date used to classify a grid is recorded in its provenance
(`prism_provisional_cutoff`, §3) and returned by `release_info`, so a stored provisional/stable flag
can be re-checked later instead of becoming a bare bool whose meaning depended on when it was
computed.

**F5 — Local spatial subsetting.** All subsetting happens **locally, after the full grid is on
disk** (server-side subsetting is foreclosed — scale & cache, §5). Scope: clip/mask to a **bounding box, an
arbitrary polygon or multipolygon, or a list of geometries** (cells outside the geometry become
`NaN` — a mask, not an aggregation; a multipolygon and a list of geometries cost no extra code, since
the containment test vectorizes over them the same way), and extract a `(time,)` series at a point by
**nearest cell** (no interpolation; a point may be given as `lon`/`lat` or a shapely `Point`). Outputs are
contract-shaped and carry the CRS. Subsetting never changes what the cache holds: the cache always
stores the full CONUS grid (§5), and a subset is derived from it on read — so one cached grid can
serve a bbox clip, a polygon mask, and a point extraction without ever being re-fetched.

**F6 — Cache (mandatory, the primary interface).** Persist fetched data so a repeated request is
served from disk and **never re-downloaded**; re-fetching requires an explicit override. The cache
is what keeps the package usable under PRISM's limits and what makes results reproducible. Detail in
the scale & cache section (§5).

**F7 — Preserve ancillary grid-package files** (`.stn.csv`, `.info.txt`, `.xml`, `.prj`, …) as
provenance rather than discarding on unpack.

**F8 — Fetch 30-year normals.** Retrieve PRISM normals (current period 1991–2020) for a variable, at
daily or monthly timestep (the annual normal is the bare-year file in the monthly set) and 800m or
4km — with the four solar variables available only at 800m — and decode them to the same contract
(the data contract, §3). Normals come from PRISM's **FTP/HTTPS mirror**, not the web service (the
verified-facts section, §2), and are static releases — so the provisional/version logic (F4) does
not apply; provenance records the normals period and vintage in place of a release date / grid count.

---

## 5. Scale, cost, and the cache

**Byte-range reads are NOT available — design around it.** The access pattern is foreclosed at three
independent levels: (1) the COG is inside a zip, not a bare `.tif`; (2) the URL is a dynamic
endpoint resolved server-side, with the real filename in a header — nothing addressable to seek
within; (3) the rate limit makes a windowed read (many requests against one URL) self-defeating —
one windowed read would exhaust the twice-per-Pacific-day budget on the first tile. **This is
download-and-cache, not lazy remote access.**

**Cost, stated plainly.** Every request returns a **full-region grid** (CONUS at the chosen
resolution — ~5,750 × 3,250 cells at 800m), because there is no server-side sub-region fetch. A
caller who wants a single field still downloads the whole grid and crops locally. So fetching a long
date range is **bandwidth- and disk-bound, not request-count-bound**. Distinct dates are not
throttled — the twice-per-Pacific-day limit is *per file* — so at the 2-second floor, N dates take
about 2N seconds. What dominates is bytes on disk: an 800m grid is ~25× the size of a 4km grid. Implications
for the library: offer subsetting (F5) so a caller works with
only the area it needs (the cache still holds the full grid — see cache requirements below), and make
**resolution an explicit choice** (the open-decisions list, §9) so the 25× difference is never a silent default.

**Cache requirements:**
- **Cache full-region grids only.** The cache stores the complete CONUS grid exactly as downloaded;
  spatial subsets (F5) are computed on read and never persisted as cache entries. This keeps the
  cache from ballooning into one stored copy per bounding box, and it is why the cache key carries no
  spatial component — a subset request can never be handed a differently-cropped grid.
- **Key on** `(element, region, resolution, date, dataset_type)`.
- **Store alongside** the data: the content hash, the release date, and the grid count.
- **Never decide freshness by re-downloading.** Query releaseDate (ranges → one call per season) and
  compare against what's cached.
- A grid that meets the **stable definition in §2** — update number maxed, older than six months,
  release date no longer advancing — may be treated as stable and never re-fetched.
- Make **"this cached grid is provisional"** a queryable property, so a user can ask which parts of
  an analysis rest on data that may still move.
- A cache **hit must never touch the network**; a version check (F4) may.

**Cache format is an open DECISION (the open-decisions list, §9).** Options: a directory of zips + sidecar manifest;
extracted COGs + JSON metadata; or a small **SQLite index over a blob directory**. SQLite is the
leaning option (cleanest release-date bookkeeping and concurrent access, at the cost of a less
inspectable cache), but it is unresolved. **Do not pick a default — this is Tim's call.**

---

## 6. Non-functional requirements, fetch discipline & guardrails

From the PRISM download limits and access constraints:

- **Download-and-cache only.** No byte-range, no `/vsicurl`, no `/vsizip`, no streaming partial COGs.
  the scale & cache section (§5) is a finding, not a preference — if it looks possible, re-read the rate limit.
- **Pacing:** **≥2 s between requests**, configurable but **never** defaulted lower.
- **Retry** with exponential backoff on **5xx and timeouts** only. **Never retry on a rate-limit
  rejection** — retrying is what escalates to an IP block. *(A rejection arrives as HTTP 200 with an
  `_error_msg_<N>.txt` filename, not a 4xx — so detect it by the payload, not the status; verified,
  the verified-facts section, §2.)*
- **Remember a refusal; don't re-request it.** When PRISM refuses a grid, record the refusal (with
  its Pacific date) and do not request that same grid again until the limit resets at the next
  Pacific midnight — re-requesting a refused grid is itself an offense that pushes toward an IP block.
  This is why "never retry" is not enough on its own: a later, *independent* request for the same
  grid (from a loop, a retry wrapper, or another pipeline stage) must be short-circuited too. The
  record is not a permanent cache entry; it expires on its own at the Pacific-day boundary.
- **Serial by default.** Any parallelism must be opt-in, capped, and documented loudly — a PRISM
  block lands on the whole IP address that made the requests, cutting off PRISM for everything
  behind that address, not just the offending call.
- **Resumable bulk fetches** (F2): a 360-grid backfill survives interruption without restarting.
- **Identify the client in the `User-Agent`.** Being identifiable is an asset.
- **Reproducibility:** identical inputs + identical PRISM version ⇒ identical output; provenance
  attrs record which version, so a changed answer is always explainable.
- **Never infer units, day boundaries, or CRS — read them, or raise.**
- **No GDD math, no other data source, no biology, no imputation, no persistence strategy** beyond
  the local cache.

**Error behavior — fail loudly, never silently.** Every failure raises a clear, typed error that
names what was requested. The library **never** returns an empty grid, a placeholder, or an
all-`NaN` array in place of data it could not fetch — a silent empty result would flow downstream as
if it were real. Specific cases:
- **No grid available for the date** — a future date, or a gap in PRISM's record → raise, naming the
  date and element, rather than returning an empty array.
- **Date outside the served range** — a daily date before 1981-01-01, or monthly/annual before 1895
  → raise "out of range for this timestep."
- **Unrecognized element, region, or resolution** → raise, as with units (§2) — never default. A
  resolution PRISM defines but does not yet serve (**400m**) raises with that specific reason —
  "400m is not yet served by PRISM for region us" — rather than a bare unrecognized-resolution
  message, so the error tells the user *why* (a more useful answer than a stub that cannot be tested
  against the live service).
- **Rate-limit rejection** → raise a distinct, non-retryable error, so a caller can tell it apart
  from a transient 5xx and not retry into a block (§6 retry discipline). Detect it by the payload,
  not the status: it is an HTTP 200 whose `Content-Disposition` filename ends `_error_msg_<N>.txt`
  rather than `.zip` (§2).
- **Malformed grid package** — the archive is missing its `.tif` or its ancillary files → raise
  rather than returning a partial result.

Each error carries enough to act on: the date and element, and whether the condition is transient
(worth a backed-off retry) or permanent (do not retry).

---

## 7. Proposed public API (illustrative — the design spec finalizes it)

Sketch only, to make the requirements concrete. Signatures provisional.

```python
import prism_climate as pc

# F1 — one grid → DataArray (time=1, y, x), units + provenance set
da = pc.get_grid(element="tmin", date="2025-05-01", res="800m", region="us")

# F2/F3 — a date range → (time, y, x) cube (resumable; full grids cached, subset returned)
cube = pc.get_series(element="tmin", start="2025-04-01", end="2025-05-01",
                     res="4km", bbox=(-107.0, 34.0, -106.0, 35.0))

# F5 — local spatial ops
sub   = pc.clip(cube, bbox=(-107.0, 34.0, -106.0, 35.0))   # rectangle → (time, y, x)
mask  = pc.clip(cube, geometry=nm_polygon)                 # polygon mask → outside cells NaN
point = pc.extract_point(cube, lon=-106.6, lat=34.4)       # nearest cell → (time,)

# F4 — version awareness (no grid download)
info = pc.release_info(element="tmin", start="2025-04-01", end="2025-05-01", res="800m")
# -> per-date: {data_date, release_date, grid_count, provisional: bool, provisional_cutoff, data_url}

# F4 — the current stable/provisional boundary (Tim's request): one cutoff date,
# so a consumer asks PRISM where the line sits today instead of hardcoding six months
boundary = pc.provisional_boundary(element="tmin", res="800m")
# -> the most recent data date that is already stable; anything after it is provisional

# F8 — 30-year normals (1991–2020), same contract, from the FTP/HTTPS mirror (not the web service)
norm = pc.get_normals(element="tmin", timestep="monthly", month=5, res="800m")

# F6 — cache control
pc.set_cache("~/.prism-climate")
```

Open API questions for the spec: a `Client(cache=…, min_interval=…, user_agent=…)` object vs. module
functions; how the cache and pacing are configured (argument / env var / config file); sync-only vs.
an opt-in async variant later; whether `element` accepts a list.

---

## 8. Non-goals (explicitly out of scope)

- **GDD or any derived agronomic calculation** — that is `gddkit`.
- **Any other data source.** gridMET, Daymet, HRRR are served by `pygridmet`, `pydaymet`, `Herbie`;
  a project that needs them writes a thin adapter there. (gridMET's daily temperature is itself
  bias-corrected against PRISM, so it is not an independent check.) Data-source question is settled:
  **all PRISM** — naming is safe as PRISM-specific.
- **Traces, ensembles, detrending, analog-year selection, forecasting** — application-side.
- **Any weevil/pest biology** — biofix, base temperature, stage thresholds are app/config.
- **Zonal statistics / aggregation** — summarizing cells to a per-polygon value (a mean, a count) is
  the caller's job (aggregation order is a project-level decision that should stay visible in project
  code). Clipping/masking to a bbox **or polygon** *is* in scope (F5); *aggregating* over one is not.
- **Reprojection beyond exposing a usable CRS.** No plotting. (Normals **are** in scope — F8.)
- **Cloud/object-store persistence, Zarr, imputation policy.**
- **Writing output files.** The library returns `xarray` objects; the user writes them with
  xarray/rioxarray's own writers (`.to_netcdf`, `.rio.to_raster`, `.to_zarr`). A `save()` wrapper
  would only add a name to remember and a format to keep compatible, improving on none of them.
- **Unit conversion** (e.g. °C→°F) for 0.1 — PRISM serves °C and mm, and the library never restamps
  them silently; reading units rather than inferring them is its strongest guarantee. A possible
  future opt-in (explicit, never a default, never part of the §3 contract) is in the deferred list
  (§9).
- **Regions other than `us`** until PRISM implements them; **400m** until implemented.

---

## 9. Open decisions & TODOs — do not resolve unilaterally

On DECISION/TODO items, **stop and ask** rather than choosing a default.

**How the open questions about PRISM get answered — probes, not tests.** Several of the questions
here can only be settled by watching the live service behave — the 12Z day boundary, the rate-limit
behavior on the wire, the normals endpoint, the version threshold. We answer these with *probes* —
small scripts that fetch from the live PRISM service to record what it actually does. A probe is a
different thing from a test, and the two live in different places:

- **A probe** asks "what does PRISM actually do?" It talks to the live service, it never runs in
  continuous integration (CI), and it does not ship with the package. Its durable output is a
  written, dated finding, not a pass/fail. Probes live in the top-level `probes/` directory, with
  their findings recorded in `probes/findings.md`.
- **A test** asks "does our code do what we intend?" It runs against synthetic fixtures with no
  network, runs in CI on every push, and ships in the source distribution. Tests live in `tests/`.

The one crossing point: the day-boundary probe establishes the hours -> day conversion (which time zone?) once against station observations, and that fact then becomes a test that ensures that the delivered grid carries the day-definition used by PRISM and PRISM's own date label (`tests/test_day_boundary.py`).

Note: When a probe closes a question here, we fold the answer into this
document — a finding left only in `probes/findings.md` is a decision few users will see.

**Settled (record, don't reopen):**
- **All-PRISM** data source — no URMA or other source (the non-goals, §8).
- **No cloud-native PRISM mirror exists**, so download-and-cache stands (scale & cache, §5).

**Clarified by the web-service docs (the verified-facts section, §2):** native format is **COG** (not
BIL); the releaseDate path uses a single slash.

**Resolved by the probes (folded into the body — recorded here so they are not reopened):**
- **The 12Z day boundary** — a grid dated D is the 24 h ending 1200Z on D (window `W_12Z_end_D`),
  established against USCRN station observations over two sweeps (21 days in March 2025, and 12 dates
  across the seasons of 2024–2025); that window won every station-and-element case (MAE 0.4–1.6 °C,
  correlation 0.90–1.00). Because it ends near 5–6 AM local, the value is drawn almost entirely from
  the **previous local calendar day's** weather — a one-day offset a consumer must respect. Folded
  into "Day boundary — established" (the verified-facts section, §2) and the `prism_day_definition`
  attr (the data contract, §3). *Still to do:* `tests/test_day_boundary.py` — a small format check
  that a decoded grid carries the `prism_day_definition` string and keeps PRISM's own date label
  (the library records the boundary, it does not compute one). Build sequence, §11. Evidence:
  probes/findings.md §1.
- **The rate-limit rejection on the wire** — a refusal is **HTTP 200** with a
  `<gridname>_error_msg_<N>.txt` filename (not a `.zip`), and the cap is **two downloads per
  Pacific-time calendar day**. Folded into "Rate limits" and "How a refusal looks on the wire" (the
  verified-facts section, §2) and the fetch-discipline rules (§6). One sub-question stays open —
  whether a *failed* attempt also counts toward the cap — but it **must not be tested deliberately**
  (repeated offenses risk an IP block); answer it only as a safe side effect of other work. Evidence:
  probes/findings.md §2.
- **The version counters** — the **gridCount service** is the authoritative update number (1–8; it
  read 8 for every stable grid sampled across 2024–2025), and the package's
  `PRISM_DATASET_RELEASE_NUMBER` is a *different*, sometimes-absent counter that must not be used for
  it. Folded into the version-signal facts (the verified-facts section, §2) and the `prism_grid_count`
  attr (the data contract, §3). Evidence: probes/findings.md §4.
- **The releaseDate service and the provisional/stable rule** — the releaseDate service returns a
  five-field row per date (space-delimited text, or JSON as a positional array; single date or a
  range in one call) and is populated for old dates too. Walking it across recent months, the grid
  count climbs like a monthly odometer to its maximum of 8 at ~6–7 months old — matching the schedule
  PRISM states in every grid's `.xml` (8 daily versions: D+1, D+5, then ~monthly; 7 monthly). So the
  rule is *provisional while the grid count is below the maximum, stable once it reaches it*, and the
  boundary is the newest data date at the maximum — a **queried date, not a hardcoded six months**
  (which would misclassify grids near the boundary). A grid-download double-check on two provisional
  grids confirmed the package fields line up with the services, and PRISM's `.xml` also states the
  12Z day boundary in words. Folded into the version-signal facts and the "what provisional means"
  block (the verified-facts section, §2). Evidence: probes/findings.md §4. *Still open:* whether a
  stable grid's release date can still advance in a future bulk reprocess is handled by the
  release-date staleness check, not assumed away.
- **The normals endpoint and package** — normals are **not on the web service** (the old
  `/data/public/normals` path was retired in the Oct 2025 migration; the current web-service doc says
  normals are FTP/website only). They come from PRISM's anonymous FTP, mirrored over HTTPS at
  `data.prism.oregonstate.edu`, under `/normals/<region>/<res>/<variable>/<timestep>/…_avg_30y.zip`,
  keyed by a 2020 placeholder year (daily `2020MMDD`, monthly `2020MM`, annual `2020`), at daily and
  monthly timesteps only, with the four solar variables offered at 800m only. The package is the same
  COG grid package as the time-series data, minus the version-service fields; `.stn.csv` rides only
  with the monthly normal; the period lives in the `.xml` and the vintage in `PRISM_DATASET_VERSION`;
  and `PRISM_DATASET_TYPE` is compound and cannot be used to detect a normal (the solar normals lack a
  `normals` segment). All four solar units verified — MJ m⁻² day⁻¹ for the three radiation variables,
  unitless (`none`) for `soltrans`. Folded into the normals blocks and solar units table (the
  verified-facts section, §2) and the normals provenance attrs (the data contract, §3). Evidence:
  probes/findings.md §3.

**Blocking TODOs (currently open):**
1. **Cache format** (scale & cache, §5): a directory of zips + manifest, extracted COGs + JSON, or a
   SQLite index over a blob directory (SQLite leaning, unresolved). **Tim's call.**
2. **Claim the PyPI name + configure pending Trusted Publishers** on PyPI *and* TestPyPI, keyed on the
   four constants that must never change once the publisher is configured (packaging §2, §6): org
   `goldenrod-analytics`, repo `prism-climate`, workflow `publish.yml`, environment `pypi`.
3. **Release timing** — the intellectual-property (IP) benefit comes from a public repo whose commit
   dates predate the purchase order, separable from the PyPI upload; hold the substantive PyPI release
   until after the current engagement (`distribution-options.md`). A real, minimal, tested `0.1.0`
   claims the name early — **not** a placeholder squat.
4. **Normals version selection (new — from the design review, PR #2).** F8 fetches the *current*
   1991–2020 normals vintage. A user may want a *specific* older vintage (with the default staying the
   most recent), a warning when a newer vintage exists, and perhaps a helper that lists available
   versions. PRISM keeps a `prior_versions/` directory on the data mirror that we have **not** probed,
   so pinning the scope and the API needs one more probe — of `prior_versions/`, to learn how older
   normals are exposed. **Decided: deferred to a later release** (default stays the current vintage,
   probe stays queued) — see the deferred-features list below.

*(The main probe pass is resolved — see the "Resolved by the probes" list above. The only probe that
may still be needed is the `prior_versions/` check in item 4, if normals version selection is taken
up.)*

**Still needs Tim:**
5. **Confirm the output shape** before either package's code depends on it (the data contract, §3).
   Every output is a three-dimensional `(time, y, x)` array — time, north–south, east–west — and a
   point series is `(time,)`. The library never returns a fourth dimension; assembling any higher-
   dimensional stack (multiple years, an ensemble, a scenario axis) is the caller's job. This is the
   shape `gddkit` will be written to expect, so a later change here is a breaking change to the
   coupling between the packages.
6. **FTP vs. HTTP for grid transport.** The review proposes fetching grids over PRISM's anonymous FTP
   (no documented rate limit), which would drop the *mandatory* cache and rewrite §5–§6, keeping only
   the metadata services (`releaseDate`, `gridCount`) on HTTP. The probe (probes/findings.md §5)
   confirms FTP works, delivers the byte-identical grid package, and survives 200 sequential `RETR`s
   on one connection — but from a workstation network. The decision is **gated on Tim running the
   same probe from inside the Azure Container Apps job**, where unencrypted passive-mode FTP egress
   may be firewalled. Until that run, §5–§6 stand as written; if FTP lands, the CLAUDE.md
   "download-and-cache only" boundary is updated in the same change, with the reversal recorded.

**Deferred to a later release (decided: post-0.1, in scope eventually).** Distinct from the
non-goals (§8, out of scope on principle) and the open decisions above (undecided): these are
features the library would take, deliberately held out of 0.1. Each records *why* and *what it waits
on*, so a deferral is never a bare mention.

| Feature | Why deferred | Waits on |
| --- | --- | --- |
| Unit conversion (°C→°F, opt-in) | keeps 0.1's "reads units, never infers" guarantee clean | a real user need; explicit, never a default, never in the §3 contract |
| Normals version selection (older vintages) | 0.1 serves the current 1991–2020 vintage; default stays newest | a probe of the mirror's `prior_versions/` (queued) |
| Remote read (open a COG from object storage) | 0.1 is local download-and-cache | resolving the "never byte-range" boundary (CLAUDE.md) — the one item here that touches a hard boundary |
| int16 grid storage | ~halves a multi-decade archive; irrelevant for a few days | a probe of PRISM's COG compression; opt-in only, never a default |
| Internal chunking / overviews | faster local clips if PRISM's COGs aren't internally tiled | a probe of the COG layout |
| Direct shapefile (`.shp`) reading | shapely, GeoJSON paths, and geopandas duck-typing already cover geometry input | `pyogrio` as an optional extra, only if asked |
| Async / concurrent fetching | sync matches the serial, paced fetch discipline; parallelism is deliberately discouraged | a real concurrency need — *not* resume, which is already in 0.1 (F2, §6) |

Not on this list on purpose: **resumable fetches** are already in 0.1 (F2, §6 — a re-run skips what's
already stored and continues from the first missing date), and the **FTP transport and API shape** is
an open decision (#6 above, and the design spec), not a deferral.

---

## 10. Repository structure & packaging (per `packaging-handoff.md`)

Standard `src`-layout. The packaging handoff owns all build/CI/release decisions across both
packages; the concrete values it fixes are recorded here so they're visible in one place — but
`packaging-handoff.md` remains the authority, and its guardrails (§13) apply. The module layout
below is a starting proposal (private, underscore-prefixed).

**Fixed constants (packaging §2, do not change after the Trusted Publisher is configured):**
org `goldenrod-analytics`; distribution/repo name `prism-climate`; import name `prism_climate`;
license **Apache-2.0**; Python floor **`>=3.11`**; build backend **hatchling + hatch-vcs** (version
comes from git tags, not a hardcoded string); release tag format **`v0.1.0`** (leading `v`); publish
workflow **`publish.yml`**; PyPI environment **`pypi`**.

```
prism-climate/                     # repo: goldenrod-analytics/prism-climate  (public)
├── pyproject.toml                 # hatchling + hatch-vcs; dynamic version; Apache-2.0 (SPDX); requires-python >=3.11
├── README.md                      # §3 contract verbatim; unofficial disclaimer; PRISM citation + terms; support posture
├── LICENSE                        # Apache-2.0 full text, first commit
├── CHANGELOG.md                   # starts at first commit; numerical-change policy stated at top
├── CONTRIBUTING.md                # DCO sign-off required (git commit -s)
├── .gitignore                     # dist/, *.egg-info/, .venv/, __pycache__, cache dirs, any local data dir
├── .pre-commit-config.yaml        # ruff (lint+format) + gitleaks/detect-secrets (secret scan is a hook, not a discipline)
├── src/
│   └── prism_climate/             # import name (underscore); distribution name "prism-climate"
│       ├── __init__.py            # public API (§7)
│       ├── _endpoints.py          # URL construction: time-series, normals, releaseDate, gridCount
│       ├── _fetch.py              # HTTP, throttle, backoff, rate-limit awareness, User-Agent, resumable
│       ├── _cache.py              # content-addressed store, staleness via releaseDate (§5)
│       ├── _package.py            # unzip, parse .info.txt / .stn.csv, extract the COG
│       ├── _normalize.py          # → DataArray: units, CRS, NaN, provenance attrs (§3)
│       └── _subset.py             # local bbox + polygon clip, nearest-cell point extract (§F5)
├── tests/                         # shipped in the sdist (packaging §5)
│   ├── test_endpoints.py          # pure URL construction — no network
│   ├── test_package.py            # unzip/parse against SYNTHETIC fixture grid packages (see below)
│   ├── test_normalize.py          # contract: dims, units, NaN, provenance attrs
│   ├── test_cache.py              # hit never hits network; staleness logic
│   ├── test_subset.py
│   └── test_day_boundary.py       # format check: output stamps prism_day_definition + keeps PRISM's date label (§2)
├── probes/                        # live probes against PRISM — NOT shipped, NOT run in CI (§9)
│   ├── README.md                  # what a probe is vs. a test; the fetch-safety protocol
│   ├── findings.md                # dated record of what each probe established → folds into §9
│   └── probe_*.py                 # day boundary, rate limit, version signals, normals — all done
├── docs/
│   ├── requirements.md            # this file
│   ├── design.md                  # the follow-up spec (§0)
│   └── context/                   # the input pile (already here)
└── .github/
    ├── workflows/
    │   ├── ci.yml                 # ruff check + format --check, mypy, pytest matrix, sdist round-trip — every push
    │   └── publish.yml            # on v* tags; Trusted Publishing via OIDC; needs fetch-depth: 0
    └── ISSUE_TEMPLATE/            # require a reproducible example + environment details
```

**Runtime dependencies**: `xarray`, `numpy`, `rioxarray`/`rasterio` (→ GDAL), `shapely` (polygon-clip
geometries), an HTTP client (`requests` or `httpx`); `netCDF4` only if `?format=nc` is ever supported. **Constrain, don't pin** — floors with no
ceiling (e.g. `numpy>=1.24`), an upper bound only where a break is known (packaging §5). Any runtime
dep beyond this list must be flagged, not added silently (packaging §13).

**Test fixtures — a hard rule for this package (packaging §3).** **Default to synthetic fixture grid
packages.** PRISM's terms require acknowledgment and their redistribution stance is not established,
so **do not commit a real PRISM grid** (even a small cropped one) as a fixture without first
verifying the terms permit it — and if one is used, record the terms check in a comment beside it so
nobody re-litigates it. This is why `_normalize`/`_package` logic must be testable against
hand-built fixtures, not the live service.

**Naming.** Distribution `prism-climate` (fallback `prism-io` if unavailable; `prism`, `pyprism`,
`prismio` are taken and `prism-climate` self-disambiguates from GraphPad Prism / Prisma). Import
`prism_climate`. PEP 503: `prism_climate`, `prism.climate`, `prism-climate` normalize to the same
name, but `prismclimate` does not — check **PyPI and TestPyPI separately**. Keywords: `prism, climate,
gridded, weather, xarray, cog`.

**README specifics** (packaging §10): it is the PyPI landing page rendered with no GitHub
context, so use **absolute** URLs. Must include a one-line description + install; a short "what this
does *not* do"; the §3 data contract **verbatim** (identical in both packages' READMEs); a plain
support posture (maintained as time permits, no SLA); and — specific to this package — that it is
**unofficial, not affiliated with or endorsed by Oregon State University or the PRISM Climate
Group**, reproducing PRISM's citation requirement and linking their terms of use (users inherit those
obligations).

**Versioning (packaging §11).** Stay on `0.x` deliberately (breaking changes allowed in minor
releases until the API is stress-tested). **Numerical changes never ship as a patch** — any change
that can alter output is a minor bump minimum with a dedicated `### Changed numerics` changelog entry
and updated pinned regression values. **Cache and staleness semantics count as numerical semantics**:
changing which grid vintage a user reads changes their numbers with nothing in their diff to show it.

---

## 11. Suggested build sequence (after this doc is signed off)

1. Resolve the remaining Tim item in the open-decisions list (§9) — the output-shape confirmation
   (all probe work, normals included, is now done); confirm the four Trusted-Publishing constants
   (the repo & packaging section, §10) before claiming.
2. Repo hygiene **first commit** (packaging §3): `LICENSE` (Apache-2.0), `.gitignore`, pre-commit
   hooks with secret scanning, `CHANGELOG.md` with the numerical-change policy at the top. Never
   commit client names, client data, or credentials.
3. Configure pending Trusted Publishers on PyPI **and** TestPyPI (keyed on the §10 constants).
4. Scaffold the rest of the repo (§10). Wire the sdist round-trip (packaging §9) into CI from the
   start — a broken sdist discovered at release time is expensive.
5. Build inside-out: `_endpoints` → `_fetch` + `_cache` → `_package` → `_normalize` → `_subset`,
   with the releaseDate/gridCount version logic early (cheap, no big downloads).
6. Add `test_day_boundary.py` against a hand-built fixture: a format check that a decoded grid stamps
   `prism_day_definition` (the established 12Z boundary, the verified-facts section, §2) and keeps
   PRISM's own date label — the library records the boundary, it does not compute one.
7. Ship a real, minimal, tested `0.1.0` (tag `v0.1.0`) to claim the name — **not** a placeholder
   squat; run the TestPyPI dry run before real PyPI. Defer the substantive release + announcement
   until after the current engagement (the release-timing item, §9). Tim reviews plan and code.
