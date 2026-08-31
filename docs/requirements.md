# prism-climate — Requirements

**Status:** Reviewed and approved. The authoritative, standalone statement of what the library must do, grounded in the verified PRISM web-service and FTP documentation and the live services.
**Author:** Melanie, with Claude Code.
**Date:** 2026-08-27; FTP transport adopted and simplified through review, 2026-08-29 to 2026-08-31.

**Source documents and precedence** (when they disagree, higher wins):
1. The **live PRISM services** — the web service at `services.nacse.org` and the FTP tree at
   `prism.oregonstate.edu` — verify empirically where noted.
2. **PRISM *Gridded Dataset Downloads via Web Service*** PDF (rev. 26 Mar 2025) and the companion
   **FTP** PDF (rev. 26 Mar 2025) — the services now in effect after the 1 Oct 2025 migration. PRISM's
   own website prose, and its PDFs, are sometimes stale; trust the live service over both (the FTP
   tree order in §2 is one such correction).

Two companion docs own things this document does **not** re-derive: `docs/context/packaging-handoff.md`
(build backend, `pyproject.toml`, Trusted Publishing, CI, and generalized release policy — its concrete decisions appear in the packaging and build-sequence sections, §10–11) and `distribution-options.md` (private).

> **Note on this doc's job.** This is the **authoritative** statement of *what must be true* of the
> library, grounded in the verified web-service facts. Several early DECISIONs have since been
> resolved through review (transport, cache format, output shape — see §9); the ones still marked
> DECISION or TODO are **not** resolved here — **stop and ask** on those, don't pick a default. The
> follow-up **design spec** (`docs/design.md`) says *how*.

---

## 1. Purpose

`prism-climate` is an unofficial Python client for PRISM gridded climate data (Oregon State /
NACSE). It fetches, stores, and normalizes PRISM grids into a documented `xarray` form with
provenance sufficient to reproduce a result later, plus basic local spatial subsetting. It knows
everything true about PRISM and nothing about any particular downstream science or use case.

It is the **producer** half of a two-package system. Its sibling `gddkit` (growing-degree-day
math, source-agnostic) is the **consumer**. The packages never import each other; they are coupled
only through the data contract in §3. **This package must never compute degree days.**

**Why it exists / why publish it.** There is no maintained Python client for PRISM. The mature
client is the rOpenSci R package `prism`, and as of late 2025 it had not been updated for the
October 2025 format migration — it still expects the `.bil` files PRISM no longer serves by
default. The gap is "nothing current in any language," which is the case for publishing.

**General-purpose, not single-consumer.** The library is written for any PRISM user, so it stays
agnostic to *why* a grid, date range, or normal is fetched (the non-goals, §8). All downstream science stays
application-side — forecasting, ensembling, detrending, domain-specific modeling.

---

## 2. PRISM data access — verified facts

These pin down the requirements; they are not design choices. Verified against the web-service PDF
(26 Mar 2025), the FTP PDF (26 Mar 2025), the live `services.nacse.org` examples, and the live FTP
tree at `prism.oregonstate.edu`.

**Files and metadata — two jobs, three endpoints.** The library keeps two concerns apart:
- **Files come from PRISM's directory tree**, served two ways with byte-identical contents: anonymous
  **FTP** at `prism.oregonstate.edu` (the primary transport) and plain **HTTPS** at
  `data.prism.oregonstate.edu` (a mirror of the same tree, the fallback). Every grid file — the
  time-series grids *and* the 30-year normals — lives here. **Neither protocol has a documented
  per-file rate limit.**
- **Metadata comes from the web service** at `services.nacse.org`: the two version queries
  `releaseDate` and `gridCount`, which a directory tree cannot express (below, and §4). This is the
  *only* thing the library asks the web service for — **it never fetches a file there.**

The two file protocols carry the identical tree, so the choice between them is about reachability,
not content. FTP reuses one control connection across a whole backfill, which is efficient — but its
passive-mode data connection is the kind of thing a cloud egress firewall blocks, so it was gated on
a live check that it opens from a restrictive cloud environment, now confirmed (2026-08-29,
probes/findings.md §5). Plain HTTPS on port 443 is blocked far less often, so the mirror is the
natural fallback when an FTP connection can't be opened. Because neither file path is rate-limited,
the store is a convenience rather than a mandatory cache (the destination-directory section, §5): a
miss costs latency, not a lost day.

**FTP file access (the primary transport).** Anonymous FTP at `prism.oregonstate.edu`; no
credentials, delivering the COG grid-package `.zip` (verified byte-for-byte against the web service's
copy, probes/findings.md §5). The path:
```
ftp://prism.oregonstate.edu/time_series/<region>/<an|lt>/<res>/<element>/<timestep>/<year>/
    prism_<element>_<region>_<resToken>_<date>.zip
```
- **Tree order — corrected against the live server.** The FTP PDF lists the tree as
  `category / region / resolution / dataset / …`, but the server serves
  `category / region / dataset / resolution / …`: the **`an`/`lt` dataset segment comes *before*
  resolution**, not after (verified 2026-08-27, and again from a cloud egress environment 2026-08-29;
  probes/findings.md §5). A path built from the documented order returns `550 No such file or
  directory`, which reads like a network failure rather than a path bug — so `_endpoints` must be
  built from the live order, not the PDF. The live-service precedence rule (§0) applies: the server
  wins over the PDF.
- `<an|lt>`: the modeled all-networks dataset (`an`) or the long-term 800m monthly dataset (`lt`).
  **We want `an`** — the same choice as the web service's "do not append `/lt`" rule below.
- `<res>` is `4km`/`800m`, and `<resToken>` in the filename is `25m`/`30s` — the same token pair as
  the web service. `<timestep>` is `daily` or `monthly`; the annual grid is the bare-year file inside
  `monthly/`.
- **No bulk or directory download.** FTP has no "fetch a whole folder" operation — a client pulling a
  directory issues one `RETR` per file. So a date range costs one transfer per date; the only edge
  over the HTTPS mirror is reusing one control connection across many `RETR` calls, which held across
  200 sequential fetches from a workstation and a shorter run from a cloud environment
  (probes/findings.md §5). This is why fetching stays a per-file loop (F2), not a bulk pull.
- **No metadata over FTP.** The tree holds files, not answers: nothing in it says which version or
  release date a date sits at. So version awareness and staleness stay on the metadata web service
  (below, and §4), whichever file path delivered the grid.

**HTTPS mirror (the fallback for files).** `data.prism.oregonstate.edu` serves the identical tree over
plain HTTPS — same paths, same filenames, same bytes — so a fetch is a plain GET of
`https://data.prism.oregonstate.edu/time_series/…/prism_<element>_<region>_<resToken>_<date>.zip`. The
library uses it when an FTP connection can't be opened. It has no per-file rate limit either, and the
filename is the path there too, so no header parsing is needed. **This mirror is not
`services.nacse.org`** — it is a different host: the file tree over HTTPS, not the metadata service.

**What PRISM serves (valid values, on either file path):**
- `<element>`: `ppt`, `tmin`, `tmax`, `tmean`, `tdmean`, `vpdmin`, `vpdmax` — plus the four solar
  variables, which exist only as normals (the normals block below).
- `<region>`: `us`, `hi`, `ak`, `pr` — **only `us` (CONUS) is implemented** today.
- `<res>`: `4km`, `800m`, `400m` — **`400m` not yet implemented**.
- `<date>`: `YYYYMMDD` daily (1981-01-01 → present), `YYYYMM` monthly (1895-01 →), `YYYY` annual
  (1895 →). **Daily starts 1981**; monthly/annual reach back to 1895.
- `<an|lt>`: **we want `an`** (the modeled all-networks dataset), never `lt` (the long-term 800m
  monthly set). Delivery is the default COG grid-package `.zip` (PRISM also offers `nc`/`asc`/`bil`;
  we take the COG).

**The web service — metadata only.** `services.nacse.org` answers `releaseDate` and `gridCount`
(detailed under "Version signal," below). It also has a `/data/get/` endpoint that hands back a grid,
but that endpoint carries a hard twice-per-day per-file rate limit and an IP-block risk ("Rate limit,"
below) — which is exactly why the library takes files from the FTP/HTTPS tree instead, and never
downloads a grid here.

**Response shape.** A file arrives as a **zip archive, not a raster**, on both the FTP and the HTTPS
path — and on both, **the filename is the path**, so there is nothing to parse. Naming scheme:
`prism_<variable>_<region>_<resolution>_<time_period>.zip`, where resolution in the *filename* appears
as `15s`/`30s`/`25m` (= 400m/800m/4km) — **different tokens** from the `4km`/`800m` used in the path.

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

**Rate limit on the web service's file endpoint (why the library never fetches files there).**
Download activity on the web service is continuously monitored. **If a file is downloaded twice in one
Pacific-time calendar day, no further downloads of that file are allowed until the count resets at the
next Pacific midnight.** (Verified 2026-08-27, probes/findings.md §2 — the refusal message reads "more
than twice in one day (Pacific local time)"; a Pacific *calendar day*, not a rolling 24-hour window.)
Repeated excessive activity may cause **IP address blocking**. This cap applies to file downloads from
the web service's `/data/get/` endpoint — which is exactly why the library takes files from the
FTP/HTTPS tree instead, where no such limit is documented. The `releaseDate`/`gridCount` calls the
library *does* make are small queries, not file downloads, so the cap does not touch them. Because a
cache miss can be re-fetched freely on either file path, the store is a **convenience, not a
correctness requirement** (§5). (PRISM blocks by IP regardless, so the library still paces and
identifies itself on every request — §6.)

(The web service's rate-limit refusal — an HTTP 200 whose `Content-Disposition` filename ends
`_error_msg_<N>.txt` instead of `.zip` — is documented in probes/findings.md §2. The library never
downloads files from the web service, so it never has to detect it; recorded here only so the fact
isn't lost.)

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

This library fetches the four solar variables **only** as normals (F8, at 800m) in 0.1. Two of them —
`soltotal` and `solslope` — also appear as **AN time-series** grids, including at 4km
(probes/findings.md §5); solar *time-series* is out of scope for 0.1 (deferred, §9). Their units, the
least-documented of the set, were read from live normals downloads on 2026-08-27 and match the values
above (probes/findings.md §3).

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
- **Not on the web service — the file tree only.** Normals are **not** available through the
  `/data/get/` web service. (The retired v1 service had a `/data/public/normals/` path; the Oct 2025
  migration removed it, and the current web-service doc says outright that normals are FTP/website
  only.) They live in the same file tree as the time-series grids and are reached the same way — **FTP
  at `prism.oregonstate.edu` primary, the HTTPS mirror at `data.prism.oregonstate.edu` fallback** —
  under `/normals/<region>/<res>/<variable>/<timestep>/prism_<var>_<region>_<resToken>_<period>_avg_30y.zip`.
  Like the rest of the tree, **neither path is rate-limited**, but the fetch discipline still applies —
  pace, identify, serial (§6).
- **A larger variable set** — the seven standard variables **plus four solar variables**
  (`soltotal`, `solslope`, `solclear`, `soltrans`), for region `us` and **at 800m** (the solar
  *normals* are 800m only). (`soltotal`/`solslope` also exist as AN time-series grids, including at
  4km — findings §5 — but the library fetches solar only as normals in 0.1; solar time-series is
  deferred, §9.)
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

- **Type:** `xarray.DataArray`. Dims `(time, y, x)` for grids; `(time,)` for a single extracted point,
  and `(time, point)` for several points pulled at once (the `point` dimension carries the requested
  coordinates and the nearest-cell centres).
- **`units` attr required**, CF (Climate and Forecast conventions) spelling (`degC`; `mm` for ppt). `gddkit` **raises** on missing or
  mismatched units — that only works if this side always sets it.
- **Missing data as `NaN`** in the output — no sentinel value, no fill, no interpolation. (PRISM's
  source COGs declare their own nodata as `-9999`, verified on every probed grid via the
  `.tif.aux.xml` NoDataValue — probes/findings.md §0. The library reads that value from the raster
  and converts it to `NaN`, rather than hardcoding the sentinel.)
- **Coordinates carry CRS** (`rioxarray` conventions).
- **A grid output is always three-dimensional `(time, y, x)`**; a point extraction reduces it to
  `(time,)` for one point or `(time, point)` for several. Any higher-dimensional assembly —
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
one day/month/year from the file tree (§2) — FTP primary, the HTTPS mirror as fallback. On both, the
filename is the path, so there is no header to parse.

**F2 — Fetch a date range or a date list.** Given an element and either a contiguous date range or
an explicit list of dates → retrieve every grid in it, sequentially and politely paced (the
fetch-discipline rules, §6), and **resumable** so a long fetch survives interruption without
restarting. Accepting a list, not only a contiguous range, matters for a scattered backfill — a
handful of specific dates that a range would force to fetch everything in between. **No bulk mode:**
FTP has no directory download, so a range is a per-file loop of `RETR` calls over one reused control
connection (§2), not a folder pull. Resumability falls out of the destination directory — a re-run
skips the dates already written and continues from the first missing one (§5); nothing separate
records progress.

**F3 — Decode to the contract.** Unzip → read the COG into an `xarray.DataArray` with correct
CRS/coords/`NaN`, set `units`, parse `.info.txt` (for `PRISM_DATASET_TYPE`) and `.stn.csv`, and
stamp all provenance attrs (the data contract, §3). Stack a range into a `(time, y, x)` cube along `time`.

**F4 — Version awareness.** Expose each grid's release date, grid count (1–8), and whether it is
provisional or stable (per the version-signal definition in the verified-facts section, §2). Support checking a stored grid's version against
the live service **without downloading the grid** — that is exactly what the releaseDate service
(with ranges) is for — so a consumer can decide when to re-fetch. Also expose the current
**stable/provisional boundary** directly: a call that returns the cutoff data date, so a consumer can
ask PRISM where the boundary sits today instead of hardcoding a six-month window of its own. The
boundary is a moving cutoff (§2) and is only as firm as the definition it rests on. Because the
cutoff moves, the boundary date used to classify a grid is recorded in its provenance
(`prism_provisional_cutoff`, §3) and returned by `release_info`, so a stored provisional/stable flag
can be re-checked later instead of becoming a bare bool whose meaning depended on when it was
computed.

**F5 — Spatial extent at fetch; masking and point extraction on read.** All spatial work is still
**local, after a grid is on disk** (server-side subsetting is foreclosed — §5), but it splits into
two phases, and the split is deliberate.
- **Fetch defines the extent.** A fetch takes a geometry — a point, a polygon or multipolygon, or a
  list of them (points are just degenerate polygons, so they need no special case) — unions it, takes
  its **bounding box plus a small buffer**, and crops every grid to that box as it is written (§5).
  That box is the destination's one extent, recorded in the manifest (§7). Fetching **defines the
  area; it does not mask** — the stored raster is the rectangle, so a mask nobody planned at fetch
  time can still be applied later.
- **Masking is opt-in, never the fetch default.** Setting the cells outside (or inside) a geometry to
  `NaN` is a separate, irreversible choice, so it is asked for rather than assumed: available at fetch
  and, more usually, at load time as a `mask` option (outside / inside / none). A raster is always
  rectangular, so a mask fills cells with `NaN`; it does not shrink the grid. A multipolygon or a list
  of geometries costs no extra code, since the containment test vectorizes over them the same way.
- **Point extraction takes one or more points → `(time, point)`.** Extract a series at a point by
  **nearest cell** — no interpolation, which would invent a value PRISM never modeled. Points may be
  `lon`/`lat` or shapely `Point`s, singly or as a list. The library adds the two things that
  otherwise go silently wrong: the CRS transform, and flagging any point that falls outside the grid
  (its value is `NaN` — but so is ocean, so the two must be told apart).

Outputs stay contract-shaped and carry the CRS (§3). A geometry wider than a destination's stored
extent is an error, not a silently smaller answer; a geometry entirely outside CONUS is an error
naming both bounds; partly outside → crop to the intersection and warn, since that usually means a
CRS mistake rather than an intention.

**F6 — Destination directory (user-managed).** Write each fetched grid — cropped to the destination's
extent (F5, §5) — to a directory the user controls, with a `manifest.json` recording the release
date, grid count, and the extent it covers. A repeated
request is served from disk, not re-downloaded; replacing a stored grid takes an explicit request.
The directory is what makes results reproducible; unlike the old mandatory cache it is a convenience,
not a correctness requirement, because FTP lets a miss be re-fetched freely (§5). No eviction, no size
limits, no automatic index — those are deferred (§9). Detail in §5.

**F7 — Preserve ancillary grid-package files** (`.stn.csv`, `.info.txt`, `.xml`, `.prj`, …) as
provenance rather than discarding on unpack.

**F8 — Fetch 30-year normals.** Retrieve PRISM normals (current period 1991–2020) for a variable, at
daily or monthly timestep (the annual normal is the bare-year file in the monthly set) and 800m or
4km — with the four solar variables available only at 800m — and decode them to the same contract
(the data contract, §3). Normals come from PRISM's **FTP/HTTPS mirror**, not the web service (the
verified-facts section, §2), and are static releases — so the provisional/version logic (F4) does
not apply; provenance records the normals period and vintage in place of a release date / grid count.

---

## 5. Scale, cost, and the destination directory

**Byte-range reads are NOT available — design around it.** A grid still arrives as a whole file:
(1) the COG is inside a zip, not a bare `.tif`, so there is nothing to seek within; (2) FTP and the
HTTP endpoint both transfer a whole file, not a byte window. **This is download-a-whole-grid, not
lazy remote access** — the same conclusion as before, now resting on the file's shape rather than on
the rate limit. (Reading a bare COG *from object storage* is possible once a grid has been written
out locally and re-published there — a deferred, read-only capability, §9 — but it is not how grids
are fetched from PRISM.)

**Cost, stated plainly.** Every fetch returns a **full-region grid** (CONUS at the chosen resolution
— ~5,750 × 3,250 cells at 800m), because PRISM offers no server-side sub-region fetch. A caller who
wants a single field still downloads the whole grid and crops it locally. So a long date range is
**bandwidth- and disk-bound, not request-count-bound**. Over FTP there is no per-file cap and no
courtesy 2-second floor between distinct grids, so N dates cost about N back-to-back transfers — the
constraint is wall-clock and disk, not a throttle. A whole 45-year archive at 800m is hundreds of
gigabytes and hours of transfer, which shapes the resumability story (F2) far more than any rate
limit does. What dominates is bytes on disk: an 800m grid is ~25× the size of a 4km grid. So the
library offers subsetting (F5), so a caller keeps only the area it needs, and makes **resolution an
explicit choice** (the open-decisions list, §9) so the 25× difference is never a silent default.

**The destination directory (this replaces the mandatory cache).** Because FTP has no per-file cap, a
miss costs latency, not the ability to fetch at all — so the store stops being a correctness concern
and becomes an ordinary convenience. The bytes still have to land somewhere; that somewhere is a
**directory the user controls**, not a managed cache. No eviction, no size limits, no automatic
index — for a user who wants CONUS grids it is simply where the output goes.

- **Grids cropped to the destination's extent.** A destination covers one geometry (F5, §7): each
  grid is fetched whole from PRISM, cropped in memory to that geometry's bounding box (plus a small
  buffer), and written cropped — the full CONUS zip is discarded, not stored. Every grid in a
  destination shares that one extent, so a mask or a point extraction computed on read never needs a
  re-fetch. A different area is a different destination — which FTP makes cheap, since it lets you
  re-fetch freely. (This reverses the old full-CONUS cache: that stored the whole grid because the
  rate limit made re-fetching a different crop impossible; FTP removes that reason.)
- **A `manifest.json` records what the filenames cannot** — keyed on
  `(element, region, resolution, date, dataset_type)`: the content hash, the release date, the grid
  count, and the geometry this directory covers (the fetch extent, F5 and §7). It is a small metadata
  file beside the grids, not a database.
- **Don't re-download what you already have.** A date already present is served from disk, not
  re-fetched; replacing a stored grid takes an explicit request. This is also how a range fetch
  resumes after an interruption — the directory *is* the progress marker (F2).
- **Freshness is never decided by re-downloading.** A staleness check queries the releaseDate service
  (ranges → one call per season) and compares against the release date in the manifest. **Opening the
  directory touches no network**; a version check (F4) may. A stored grid whose release date still
  matches the live one is used as is.
- **"This stored grid is provisional" stays queryable** from the manifest, so a user can ask which
  parts of an analysis rest on data that may still move.
- **No session state.** Opening a directory (`pc.open(dir)`, §7) reads the manifest and returns a
  handle indistinguishable from the one a fetch returned — so a long-running process and a fresh one
  never disagree about what the directory holds.

**Store format — resolved: a directory of cropped grids plus a `manifest.json`.** The FTP swap settles
what was an open call: with no mandatory cache, the store is the plainest thing that works — each grid
cropped to the destination extent (its `.tif` and ancillary files, not the full-CONUS zip, which is
discarded after cropping), and one JSON sidecar for the metadata the filenames don't carry. The heavier options
once on the table (a SQLite index, an eviction policy, size limits) are **deferred, not chosen**
(§9): they are grid *management*, worth adding only if a user's directory outgrows what a plain
folder handles. The README says plainly that the directory grows without bound and the user manages
it.

---

## 6. Non-functional requirements, fetch discipline & guardrails

From PRISM's access constraints. Both file paths — FTP and the HTTPS mirror — are uncapped, so the
old rate-limit machinery is gone; what remains is being a good citizen and failing loudly.

- **Download whole grids — no partial or remote reads.** No byte-range, no `/vsicurl`, no `/vsizip`,
  no streaming a partial COG. A grid is a zipped file fetched whole (§5) — a finding about the file's
  shape, not a preference; if it looks possible, re-read §5.
- **FTP is the primary file transport; the HTTPS mirror is the fallback.** Files come over anonymous
  FTP (§2), reusing one control connection across a run rather than opening one per file; when an FTP
  connection can't be opened, the library falls back to a plain HTTPS GET from the mirror
  (`data.prism.oregonstate.edu`). Both serve the same tree, and neither is rate-limited.
- **Pace, and don't hammer.** Neither file path has a documented per-file cap, but PRISM blocks by
  **IP address**, so stay polite on both — serial, a modest pace, one reused FTP connection — rather
  than opening many transfers at once. PRISM's own sample script sleeps **2 s** between requests; keep
  that as a sane floor, configurable up.
- **Retry** with exponential backoff on **5xx and timeouts** (on the mirror) and transient FTP errors
  only; never retry in a tight loop. There is no rate-limit refusal to detect any more — the library
  never touches the web service's file endpoint (§2).
- **Serial by default.** Any parallelism must be opt-in, capped, and documented loudly — a PRISM
  block lands on the whole IP address that made the requests, cutting off PRISM for everything behind
  that address (a shared cloud egress address included), not just the offending call.
- **Resumable bulk fetches** (F2): a multi-year backfill survives interruption without restarting —
  the destination directory records what has already landed, so a re-run skips it and continues from
  the first missing date (§5).
- **Identify the client.** Set a descriptive `User-Agent` on the HTTPS requests (the mirror and the
  metadata calls), and use an identifying role address as the anonymous-FTP password. Being
  identifiable is an asset.
- **Reproducibility:** identical inputs + identical PRISM version ⇒ identical output; provenance
  attrs record which version, so a changed answer is always explainable.
- **Never infer units, day boundaries, or CRS — read them, or raise.**
- **No GDD math, no other data source, no biology, no imputation, no persistence strategy** beyond
  the local destination directory.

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
- **Malformed grid package** — the archive is missing its `.tif` or its ancillary files → raise
  rather than returning a partial result.

Each error carries enough to act on: the date and element, and whether the condition is transient
(worth a backed-off retry) or permanent (do not retry).

---

## 7. Proposed public API (illustrative — the design spec finalizes it)

Sketch only, to make the requirements concrete. Signatures provisional; the design spec finalizes
them. The shape follows from the FTP-and-directory model (§5): a **fetch defines a destination** — an
area plus dates written to a directory — and everything else reads from that destination.

```python
import prism_climate as pc

# F1/F2 — a fetch defines a destination: an area (geometry) + dates, written to a directory.
# Grids come over FTP; the destination's extent is the geometry's bounding box (+ buffer), fixed here.
grids = pc.fetch("~/prism/nm", element="tmin",
                 dates=["2025-05-01", "2025-05-08", "2025-05-15"],   # a list, or start=/end=
                 geometry=nm_counties, res="800m", region="us")

# Re-open an existing destination later — no session state; the manifest is the source of truth.
grids = pc.open("~/prism/nm")
grids.geometry                             # the area this destination covers
grids.fetch(dates=["2025-05-22"])          # extend — geometry inherited, never re-passed
grids.fetch(dates=stale, replace=True)     # version bump: re-fetch grids PRISM has re-released

# F3/F5 — load to the contract; masking is a load-time choice, not baked in at fetch
da = grids.to_dataarray("tmin")                                # stored extent, no mask
da = grids.to_dataarray("tmin", mask="outside")                # NaN outside the fetch geometry
da = grids.to_dataarray("tmin", geometry=lake, mask="inside")  # mask a hole out
ds = grids.to_dataset(["tmin", "tmax"])                        # several variables → Dataset

# F5 — point extraction: one or more points → (time, point), nearest cell, CRS handled
series = grids.extract_points(points=[abq, las], ids=["ABQ", "LAS"], crs="EPSG:4326")

# F4 — version awareness, HTTP metadata only, no grid download
info     = grids.release_info(start="2025-04-01", end="2025-05-01")   # per-date release_date, grid_count
boundary = pc.provisional_boundary(element="tmin", res="800m")       # today's stable/provisional cutoff

# F8 — 30-year normals (1991–2020), same contract, from the FTP/HTTPS mirror
norm = grids.fetch_normals(element="tmin", timestep="monthly", period="202005")

# prune or delete
grids.remove(dates=["2025-05-01"], elements=["tmin"])   # returns what it removed; manifest stays coherent
grids.destroy()                                         # remove the whole destination
```

Open API questions for the spec: whether the module-level `fetch`/`open` are the only surface or a
`Client(min_interval=…, user_agent=…, transport=…)` sits behind them; how a geometry is accepted (a
shapely object, a path to GeoJSON, or anything duck-typing as a GeoDataFrame); the exact `mask` enum
(`"outside"` / `"inside"` / `None`); whether `fetch(replace=True)` is one atomic operation or
remove-then-fetch; and sync-only now vs. an opt-in async variant later. Opening a **remote** URI
read-only (build a destination locally, publish it to object storage, open it from anywhere) is a
deferred, read-only capability (§9), not part of 0.1.

---

## 8. Non-goals (explicitly out of scope)

- **GDD or any derived agronomic calculation** — that is `gddkit`.
- **Any other data source.** gridMET, Daymet, HRRR are served by `pygridmet`, `pydaymet`, `Herbie`;
  a project that needs them writes a thin adapter there. (gridMET's daily temperature is itself
  bias-corrected against PRISM, so it is not an independent check.) Data-source question is settled:
  **all PRISM** — naming is safe as PRISM-specific.
- **Traces, ensembles, detrending, analog-year selection, forecasting** — application-side.
- **Any pest or crop biology** — biofix, base temperature, and stage thresholds belong to the
  application, not this library.
- **Zonal statistics / aggregation** — summarizing cells to a per-polygon value (a mean, a count) is
  the caller's job (aggregation order is a project-level decision that should stay visible in project
  code). Clipping/masking to a bbox **or polygon** *is* in scope (F5); *aggregating* over one is not.
- **Reprojection beyond exposing a usable CRS.** No plotting. (Normals **are** in scope — F8.)
- **Writing to a remote object store, and imputation policy.** The library never writes to S3 or
  Azure Blob — credentials, multipart uploads, and concurrent writers are already handled by
  `aws s3 sync` / `azcopy`. (Opening a destination *read-only* from a remote URI is a different thing:
  a deferred, eventually-in-scope capability, §9 — not a non-goal on principle.)
- **A `save()` wrapper for decoded outputs.** The library does write the fetched grid packages to the
  destination directory (F6), but it does not wrap xarray's writers for the decoded arrays it
  returns: a `DataArray`/`Dataset` is written by the user with `.to_netcdf`, `.rio.to_raster`, or
  `.to_zarr`. A `save()` would only add a name to remember and a format to keep compatible, improving
  on none of them.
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
- **No cloud-native PRISM mirror exists**, so a grid is downloaded whole (over FTP) rather than read
  remotely by byte-range (scale & cache, §5).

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
- **The rate-limit rejection on the wire** — a refusal from the web service's file endpoint is **HTTP
  200** with a `<gridname>_error_msg_<N>.txt` filename (not a `.zip`), and the cap is **two downloads
  per Pacific-time calendar day**. This is exactly why the library never fetches files from the web
  service — it uses the uncapped FTP/HTTPS file tree instead — so it never has to detect the refusal.
  The finding is now context (folded into the rate-limit note, §2), not active behaviour, and the old
  open sub-question (whether a *failed* attempt also counts) is moot for the same reason. It **must
  not be tested deliberately** regardless. Evidence: probes/findings.md §2.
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
- **FTP as the primary grid transport** — resolved 2026-08-29. The decisive test (does passive-mode
  FTP open from a restrictive cloud egress environment?) passed: the probe connected, listed a full
  year, and moved 270 MB, so egress does not block it. FTP delivers the byte-identical grid package
  as the web service and reuses one control connection across many `RETR`s; the live tree serves
  `time_series/<region>/<an|lt>/<res>/…` (dataset *before* resolution, correcting the PDF). So grids
  now come over FTP, with the HTTPS mirror (`data.prism.oregonstate.edu`) as the fallback for files,
  and the metadata services (`releaseDate`, `gridCount`) staying on the web service. Folded into
  §2 (the file tree as the data source), §5 (destination directory replaces the mandatory cache), §6
  (fetch discipline sheds the rate-limit machinery — both file paths are uncapped), and F1/F2/F5/F6/§7.
  **This reverses the earlier "download-and-cache only" boundary; the reversal and its reasoning are
  recorded in item 6 below and in CLAUDE.md.** Evidence: probes/findings.md §5.

**Blocking TODOs** (numbered for cross-reference — of these, only items 2 and 3 are still open; item 1
is resolved, item 4 is deferred):
1. **Cache format — RESOLVED (2026-08-29, follows from item 6).** With FTP landed and the *mandatory*
   cache dropped (§5), the store is the plainest thing that works: a directory of cropped grids plus a
   `manifest.json`. The heavier options once weighed — a SQLite index, an eviction policy, size limits
   — are **deferred, not chosen** (they are grid *management*, added only if a directory outgrows a
   plain folder). No longer open.
2. **Claim the PyPI name + configure pending Trusted Publishers** on PyPI *and* TestPyPI, keyed on the
   four constants that must never change once the publisher is configured (packaging §2, §6): org
   `goldenrod-analytics`, repo `prism-climate`, workflow `publish.yml`, environment `pypi`.
3. **Release timing** — governed by the release policy in `packaging-handoff.md` (and the private
   `distribution-options.md`). The name is claimed with a real, minimal, tested `0.1.0`, **not** a
   placeholder squat.
4. **Normals version selection (new — from the design review, PR #2).** F8 fetches the *current*
   1991–2020 normals vintage. A user may want a *specific* older vintage (with the default staying the
   most recent), a warning when a newer vintage exists, and perhaps a helper that lists available
   versions. PRISM keeps a `prior_versions/` directory on the data mirror that we have **not** probed,
   so pinning the scope and the API needs one more probe — of `prior_versions/`, to learn how older
   normals are exposed. **Decided: deferred to a later release** (default stays the current vintage,
   probe stays queued) — see the deferred-features list below.

*(The main probe pass is resolved — see the "Resolved by the probes" list above. Two probes remain
queued, both only if the matching deferred feature is taken up: the `prior_versions/` check (normals
version selection, item 4) and the solar time-series check (the deferred-features list below).)*

**Resolved by review (items 5 and 6):**
5. **Output shape — RESOLVED (confirmed in review):** every output is a three-dimensional
   `(time, y, x)` array — time, north–south, east–west — and a point series is `(time,)` (or
   `(time, point)` for several points). The library never returns a fourth dimension; assembling any
   higher-dimensional stack (multiple years, an ensemble, a scenario axis) is the caller's job. This
   is the shape `gddkit` will be written to expect, so a later change here would be a breaking change
   to the coupling between the packages — but the reviewer confirmed it, so the code is written to it.
6. **FTP vs. HTTP for grid transport — RESOLVED (2026-08-29): FTP.** This was gated on one live check
   — that unencrypted passive-mode FTP egress is not firewalled from the restrictive cloud environment
   the library runs in. That probe passed (probes/findings.md §5): it connected, listed a full year,
   and moved 270 MB, on top of the earlier workstation run that confirmed a byte-identical package and
   200 sequential `RETR`s on one connection. So **files (grids and normals) now come from the FTP/HTTPS
   file tree — FTP primary, the HTTPS mirror fallback — and the web service (`releaseDate`,
   `gridCount`) is metadata-only.** The rewrite this drove: §2 makes the file tree the data source
   (with the corrected `dataset`-before-`resolution` tree order); §5 replaces the mandatory cache with
   a user-managed destination directory (the rate limit stops being the architectural constraint); §6
   sheds the rate-limit and refusal machinery, since neither file path is capped; and the functional
   requirements for fetching, subsetting, and the store (F1, F2, F5, F6) and the illustrative API
   sketch (§7) follow.

   **Reversal recorded.** This overturns the earlier "**download-and-cache only**" boundary, which was
   written entirely on the HTTP web service's twice-per-Pacific-day rate limit. *Why it reverses:* that
   limit was the sole reason the cache was mandatory and re-fetching was expensive — and FTP has no
   such per-file cap, so a miss costs latency, not a lost day. "Download-and-cache" becomes
   "download-whole-grids-to-a-directory": still no byte-range or partial-COG reads (the file's shape
   forecloses those, §5), but the *cache-is-correctness* framing is gone. CLAUDE.md's boundary is
   updated in the same change to match.

**Deferred to a later release (decided: post-0.1, in scope eventually).** Distinct from the
non-goals (§8, out of scope on principle) and the open decisions above (undecided): these are
features the library would take, deliberately held out of 0.1. Each records *why* and *what it waits
on*, so a deferral is never a bare mention.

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

Not on this list on purpose: **resumable fetches** are already in 0.1 (F2, §6 — a re-run skips what's
already stored and continues from the first missing date); the **FTP transport** is now resolved
(#6 above), not deferred; and the **API shape** is finalized in the design spec, not held back.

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
├── .gitignore                     # dist/, *.egg-info/, .venv/, __pycache__, any local destination/output dir
├── .pre-commit-config.yaml        # ruff (lint+format) + gitleaks/detect-secrets (secret scan is a hook, not a discipline)
├── src/
│   └── prism_climate/             # import name (underscore); distribution name "prism-climate"
│       ├── __init__.py            # public API (§7)
│       ├── _endpoints.py          # URL construction: time-series, normals, releaseDate, gridCount
│       ├── _fetch.py              # files: FTP (primary) + HTTPS mirror (fallback); metadata: web service; pace, identify, resumable
│       ├── _store.py              # destination directory + manifest.json; staleness via releaseDate (§5)
│       ├── _package.py            # unzip, parse .info.txt / .stn.csv, extract the COG
│       ├── _normalize.py          # → DataArray: units, CRS, NaN, provenance attrs (§3)
│       └── _subset.py             # bbox crop at fetch, polygon mask on read, nearest-cell point extraction (F5)
├── tests/                         # shipped in the sdist (packaging §5)
│   ├── test_endpoints.py          # pure URL construction — no network
│   ├── test_package.py            # unzip/parse against SYNTHETIC fixture grid packages (see below)
│   ├── test_normalize.py          # contract: dims, units, NaN, provenance attrs
│   ├── test_store.py             # served-from-disk never hits network; staleness logic; manifest round-trip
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
geometries), an HTTP client (`requests` or `httpx`) for the metadata services and the HTTPS-mirror
file fallback; FTP uses the standard-library `ftplib`, so it adds **no** dependency. `netCDF4` only if `?format=nc` is ever
supported; `fsspec` only if remote read lands (deferred, §9). **Constrain, don't pin** — floors with
no ceiling (e.g. `numpy>=1.24`), an upper bound only where a break is known (packaging §5). Any
runtime dep beyond this list must be flagged, not added silently (packaging §13).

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
and updated pinned regression values. **Store and staleness semantics count as numerical semantics**:
changing which grid vintage a user reads changes their numbers with nothing in their diff to show it.

---

## 11. Suggested build sequence (after this doc is signed off)

1. Confirm the four Trusted-Publishing constants (the repo & packaging section, §10) before claiming
   the PyPI name (open-decisions list, §9 item 2). The transport, cache-format, and output-shape
   decisions are already resolved (§9); all probe work, normals included, is done.
2. Repo hygiene **first commit** (packaging §3): `LICENSE` (Apache-2.0), `.gitignore`, pre-commit
   hooks with secret scanning, `CHANGELOG.md` with the numerical-change policy at the top. Never
   commit client names, client data, or credentials.
3. Configure pending Trusted Publishers on PyPI **and** TestPyPI (keyed on the §10 constants).
4. Scaffold the rest of the repo (§10). Wire the sdist round-trip (packaging §9) into CI from the
   start — a broken sdist discovered at release time is expensive.
5. Build inside-out: `_endpoints` → `_fetch` + `_store` → `_package` → `_normalize` → `_subset`,
   with the FTP grid transport and the HTTP releaseDate/gridCount version logic early (the metadata
   calls are cheap, no big downloads).
6. Add `test_day_boundary.py` against a hand-built fixture: a format check that a decoded grid stamps
   `prism_day_definition` (the established 12Z boundary, the verified-facts section, §2) and keeps
   PRISM's own date label — the library records the boundary, it does not compute one.
7. Ship a real, minimal, tested `0.1.0` (tag `v0.1.0`) to claim the name — **not** a placeholder
   squat; run the TestPyPI dry run before real PyPI. Defer the substantive release + announcement
   per the release-timing policy (§9). The reviewer reviews the plan and code.
