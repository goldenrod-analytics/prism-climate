# Probe findings

What we learned by running the probes against the live PRISM web service. This is the durable
record — the scripts are the means, these findings are the point.

**How to use this file.** Each probe gets a section. Until a probe runs, its section states the
question and stays marked *Open*. When it runs, record the date, what was observed, the evidence
(request URLs, response headers, status codes, file listings), and the conclusion. Then fold the
conclusion into `docs/requirements.md` in the same change, and note here which section it updated.

A finding is a snapshot of what PRISM did on a date. PRISM already changed once (the October 2025
migration). If a later symptom suggests it changed again, re-run the probe and add a new dated
entry below the old one rather than editing the old one away.

---

## 0. Daily grid-package structure — foundational (requirements §2 table)

**Question.** What is actually inside a daily PRISM grid package? Confirm the §2 file table for
the time-series product: which files are present, the contents of `.info.txt` (does
`PRISM_DATASET_TYPE` appear, marking AN vs LT?), and the columns of `.stn.csv` — in particular,
whether `.stn.csv` carries a **per-station daily value**, which the day-boundary probe (#1)
depends on.

**Why first.** It is the cheapest live contact with PRISM (one download), it stands up the shared
fetch helper (`_common.py`), and its result decides the final design of probe #1.

**Probe.** `probe_grid_package.py` — one request: `tmax`, `us`, `4km`, `2025-03-09` (a stable,
past grid, out of the revision window; inside the March DST window probe #1 will use).

**Status.** Run 2026-08-27. Confirmed the package shape; **found that `.stn.csv` carries no
station values**, which forces a redesign of probe #1 (see below).

**Finding (2026-08-27).** One live download of `tmax / us / 4km / 2025-03-09` — HTTP 200,
3,179,979 bytes.

- **Filename tokens confirm §2.** The `Content-Disposition` filename is
  `prism_tmax_us_25m_20250309.zip`: the request path token `4km` appears as `25m` in the
  filename, and the name comes from the header, not the URL.
- **Package contents match the §2 table** — seven files: `.tif`, `.info.txt`, `.stn.csv`, `.xml`,
  `.prj`, `.stx`, `.tif.aux.xml`. No surprises.
- **Nodata value is `-9999`.** The `.tif.aux.xml` declares `<NoDataValue>-9999</NoDataValue>`, and it
  read `-9999` on **every** grid probed since — time-series (§1) and normals (§3) alike. The COG
  carries its own nodata, so the decode layer should read it from the raster and map it to `NaN`
  rather than hardcode `-9999`. Folded into the data contract (requirements §3).
- **`.info.txt` is `KEY: value` lines.** Notable, with consequences for the requirements:
  - `PRISM_DATASET_TYPE: an91/r2112` — **not** the bare `AN` / `LT` that §2 and §3 assume. It is
    a compound token (dataset `an91`, run `r2112`). The §3 provenance attr `prism_dataset_type`
    needs its expected form corrected, and the parser must not assume a two-value enum.
  - `PRISM_DATASET_RELEASE_NUMBER: 8` — the update number (grid count) is present **inside the
    package**, not only from the gridCount service. Here it is 8, the daily maximum, consistent
    with a stable March-2025 grid. Relevant to F4 and the cache's version bookkeeping.
  - Also present: `PRISM_DATASET_VERSION: D2`, `PRISM_CODE_VERSION: 16.1-...`,
    `PRISM_DATASET_CREATE_DATE: 20250914`. Remarks say the **4km grid is upscaled from the 800m
    grid with a Gaussian filter** — 4km is derived, not independently modeled. (No effect on the
    day boundary, which is a time convention, but worth knowing.)
- **`.stn.csv` — the load-bearing finding for probe #1.** Layout: line 1 is a description
  sentence, line 2 is the header `Station, Name, Longitude, Latitude, Elevation(m), Network,
  station_id`, then 27,426 data rows. Example row: `ABEI, ABERDEEN, -112.8267, 42.9533, 1341,
  AGRIMET, 1`.
  - **There is no temperature value and no observation-time column.** `.stn.csv` is a station
    *list* — id, name, location, source network — not the per-station daily values PRISM ingested.
  - **This breaks the planned station-to-station comparison for probe #1**: there is no PRISM-side
    value to match a re-aggregated hourly window against. Probe #1 must instead compare against the
    **PRISM grid cell** at each station.
  - The `Network` column (`AGRIMET`, …) and the network `Station` code (`ABEI`) identify the
    source, but neither is a GHCNh id and `station_id` is a PRISM-internal integer — so mapping a
    PRISM-listed station to an hourly source is its own step, not a direct id lookup.

**Follow-up run (2026-08-27): `.xml` dumped, plus a second grid** (`tmax / us / 4km / 2024-07-15`).

- **The `.xml` does not define `an91/r2112`.** The FGDC lineage/process step only says "created
  via the PRISM modeling process," and the abstract is generic. The token appears **only** in
  `.info.txt`, unglossed. Decoding of `91` and `r2112` stays inference; to confirm it we would
  have to consult PRISM's own docs or email them (`prism_orders@nacse.org`). Store it verbatim.
- **Release number is NOT capped at 8 — or is a different counter than gridCount.** The
  2024-07-15 grid reports `PRISM_DATASET_RELEASE_NUMBER: 9`, while the 2025-03-09 grid reported
  8. Requirements §2 asserts daily grids top out at 8 (and the `gridCount` service returns 1–8).
  So either the cap is wrong, or `PRISM_DATASET_RELEASE_NUMBER` (in the package) and the
  `gridCount` service value are **two different numbers**. **Do not assume they are equal.**
  → carried to probe #4 (version signals), which must reconcile the two.
- **Bonuses from the `.xml`:** units confirmed as `Degrees C` (range −100 to 100), corroborating
  §2. The `<logic>` element points to PRISM's network list at
  `https://www.prism.oregonstate.edu/documents/PRISM_datasets.pdf` and notes all station data are
  quality-controlled by PRISM — useful for choosing day-boundary stations (probe #1).

**Feeds back into requirements (flagged, not yet edited):** §2 (dataset-type token is a compound
string, not an `AN`/`LT` enum; and the release-number-vs-gridCount question above) and §3
(`prism_dataset_type` expected value; store the token verbatim).

---

## 1. The 12Z day boundary — requirements §2 (Day boundary)

**Question.** A PRISM "day" is the 24 hours ending at 12Z, not local midnight. How do `tmin` and
`tmax` attribute to the labeled calendar date? Establish it against station observations, not from
the docs.

**Priority.** Highest. Nothing downstream is trustworthy until this is pinned.

**Update (2026-08-27, from probe #0): the clean station-to-station plan is out.** `.stn.csv`
lists stations but carries **no daily value**, so there is nothing on the PRISM side to match a
re-aggregated hourly window against. The comparison target becomes the **PRISM grid cell** at the
station location instead — noisier (interpolation is now in the loop), so it needs the discipline
below to stay decisive. The rest of the approach stands.

**Approach (station-to-station target superseded above; final design still pends).**
- ~~Use the stations PRISM itself lists in each grid's `.stn.csv`, and pull their **hourly** obs
  from **GHCNh** by station ID. Compare **station-to-station** against PRISM's own `.stn.csv`
  value.~~ — not possible; `.stn.csv` has no value column.
- Test three candidate windows for label D, all converted with **IANA timezone names** (so DST
  and Arizona's non-observance are handled correctly): `W_local(D)` local midnight→midnight;
  `W_12Z→D` (24 h ending 12Z on D); `W_12Z→D+1` (24 h ending 12Z on D+1).
- **tmin is the main discriminator** — `W_local` and `W_12Z→D+1` overlap all afternoon, so tmax
  rarely separates them; they diverge around the dawn minimum.
- Stations: four across zones — one **Arizona** (`America/Phoenix`, a fixed-offset control), plus
  `America/Denver`, `America/New_York`, `America/Los_Angeles`.
- Window: two–four weeks **straddling the 9 March 2025 DST transition**, so the fixed-12Z vs
  local-day hypotheses make visibly different predictions across the change.
- Report not just the best window but **whether one window fits all stations or scatters** —
  scatter would reveal that PRISM inherits per-station observation-time conventions rather than a
  single global day definition, which matters for a GDD sum.

**Status.** Resolved by the full sweep (see finding). Still to do: fold the result into
`requirements.md` (fold into §2 "Day boundary", pin `prism_day_definition`) and build `tests/test_day_boundary.py`.

**Finding (2026-08-27; n=21 dates, 1–21 March 2025; USCRN hourly vs PRISM 4 km cell).** A PRISM
daily grid labeled with date D corresponds to the **24 hours ending at 12:00 UTC on D**
(`W_12Z_end_D` = 12Z on D−1 → 12Z on D). That window won for every station and both elements, and
it is the only one whose values move with PRISM day to day.

| Station (zone) | element | best window MAE | next-best MAE | winner r |
| --- | --- | --- | --- | --- |
| Tucson, AZ (Phoenix, no DST) | tmax | **0.87** | 4.95 | 1.00 |
| Tucson, AZ | tmin | **0.51** | 1.98 | 0.94 |
| Boulder, CO (Denver) | tmax | **0.34** | 3.73 | 1.00 |
| Boulder, CO | tmin | **0.97** | 2.58 | 0.96 |
| Asheville, NC (New York) | tmax | **0.65** | 4.67 | 0.99 |
| Asheville, NC | tmin | **1.06** | 1.45 | 0.96 |
| Bodega, CA (Los Angeles) | tmax | **1.98** | 2.20 | 0.89 |
| Bodega, CA | tmin | **0.43** | 0.69 | 0.95 |

*(next-best window is `W_local` in every row; its r sits at 0.04–0.85.)*

Reading of the result:
- **The 12Z-ending-on-D convention holds across all four zones**, including Arizona, whose offset
  never shifts — so PRISM imposes **one global day boundary**, it does not inherit a per-network
  observation time. (Tested on four USCRN stations; a wider network mix would harden this.)
- **Consequence for a consumer:** because the window ends at ~5–6 AM local, PRISM's value for date D
  is drawn almost entirely from the **previous local calendar day's** weather — the afternoon high
  in `W_12Z_end_D` is D−1's afternoon. This is the one-day offset requirements §2 warns about; `gddkit` must
  attribute a PRISM date accordingly.
- **The ~0.3–1 °C residual** for the winning window is expected — a point station versus a 4 km cell
  (itself upscaled from 800 m), an elevation mismatch, and hourly binning — not a sign of the wrong
  window. Bodega tmax has the narrowest margin (marine site, small diurnal range, so the windows
  overlap more), but the winner is unambiguous by correlation there (0.89 vs 0.04).
- **`prism_day_definition` (§3) is confirmed and can be made precise:** "24 h ending 1200Z on the
  labeled date."

**Reconfirmed across seasons and two years (2026-08-27).** A second sweep over 12 dates sampled
from Jan/Mar/May/Jul/Sep/Nov of 2024 and 2025 (covering both DST directions) gave the same result:
`W_12Z_end_D` won all eight station/element cases, MAE 0.4–1.6 °C, winner r 0.90–1.00. So the
convention holds well beyond the single March window. (One tmax date, 2024-07-15, was skipped: its
download budget was already spent on the earlier `.xml` inspection — see §2.)

**Graduates to a test.** Once established, lock the result into `tests/test_day_boundary.py`, run
against a fixture we build by hand — never the live service, and never a committed PRISM grid.

---

## 2. Rate-limit behavior on the wire — requirements §2 (Rate limit)

**Question.** Two parts:
- (a) When PRISM refuses a second download of the same file within 24 hours, what HTTP status and
  body come back? The client needs to detect a rejection rather than retry into it.
- (b) Does a *failed* attempt count toward the two-downloads-per-file-per-24-hours cap? If it does,
  even bounded retries spend the file's budget.

**Danger.** Triggering the limit is the whole point of this probe, and it is the behavior that can
escalate to an IP block. Run it only under the safety protocol in `README.md`.

**Status.** Part (a) answered **incidentally** on 2026-08-27 — no deliberate rate-limit probe was
run. Part (b) still open, and should NOT be tested deliberately (see below).

**Finding (2026-08-27, tripped by accident and safely).** The day-boundary sweep requested
`tmax/us/4km/2024-07-15` a third time in one day (the two `.xml` inspection runs had already
fetched it twice), so PRISM refused it. One throwaway file, an identifiable User-Agent — the refusal
was captured without risking anything further. Wire signature:
- **HTTP 200** — a refusal is *not* a 4xx/429; the status code alone cannot detect it.
- **`Content-Type: application/octet-stream`** — same as a real grid.
- **`Content-Disposition` filename:** `prism_tmax_us_25m_20240715_error_msg_4.txt` — a `.txt` ending
  in `_error_msg_<N>`, where a grid returns a `.zip`. **This is the reliable detection signal.**
- **Body (189 bytes):** "You have tried to download the file prism_tmax_us_25m_20240715.zip more than
  twice in one day (Pacific local time).  Note that repeated offenses may result in your IP address
  being blocked."

Consequences for the library:
- **A 200 is not proof of success.** The client must confirm the payload is a zip (or that the
  filename ends `.zip`, not `_error_msg…txt`) before treating it as a grid. Encoded already in
  `_common.RateLimitRejection`; the probes record a refusal as a marker dated with the Pacific day,
  which skips the file for the rest of that Pacific day and then expires on its own — so nothing
  re-requests a refused file, and no one has to remember to clear a flag once the limit resets.
- **The window is a *Pacific calendar day*, not a rolling 24 h.** §2's "twice in a 24-hour period"
  should read "twice per Pacific-time calendar day" — the count resets at Pacific midnight.
- **Part (b) — now moot (the library never downloads files from the web service, requirements §2):**
  whether a *failed* attempt itself counts toward the cap is not answerable from this incident (the
  two successful downloads already reached the cap of two), and no longer matters for the library. Do
  **not** probe it deliberately — "repeated offenses" risk a block.

---

## 3. Normals endpoint and package contents — requirements §2 (30-year normals) and F8

**Question.** Confirm the normals path `…/data/public/normals/<res>/<element>/<date>` against the
live service: the exact syntax, whether a `region` segment applies, the delivered format (a COG
grid package?), and the contents of the normals grid package — especially whether `.stn.csv` is
present and what it means for a 30-year product rather than one dated model run.

**Status.** Answered 2026-08-27. **There is no normals web-service endpoint** — normals are
FTP/website only (first finding below). The FTP/HTTPS mirror was then probed and the normals
packages characterized (second finding). The solar-variable units needed one 800m download (solar
normals exist only at 800m); they were read and confirmed below (third finding).

**Finding (2026-08-27; `probe_normals.py` plus the authoritative web-service PDF).**

- **The documented `/data/public/normals/` path is retired.** A request to
  `…/data/public/normals/4km/tmin/05` returned HTTP 200 but an HTML notice, not a grid: *"PRISM web
  services have been centralized to provide 4km and 800m data for all regions from a single public
  web service… update your web service calls…"* with an example pointing at the ordinary
  `…/data/get/us/800m/ppt/20250624` time-series endpoint. So the normals path our requirements
  carried came from the **old (v1) web service, which PRISM disabled on 30 September 2025**.
- **The current PDF says normals are not on the web service at all.** *PRISM Gridded Dataset
  Downloads via Web Service* (last updated 26 Mar 2025, the version now in effect) states verbatim:
  *"NOTE: The PRISM 30-year normals are not available via this web service. They can be downloaded
  via FTP, or on the PRISM website."* The unified `/data/get/` service lists only the seven
  time-series variables and only daily/monthly/annual date tokens — no normals token, no solar
  variables.
- **Conclusion.** To fetch normals, the library must use PRISM's **FTP** or scrape the **website** —
  a different access mechanism from the `/data/get/` web service the rest of the library targets, and
  one the current fetch-discipline rules (built around the web service) don't yet cover. This is a
  design decision, not a probe question: F8 (fetch normals), the normals provenance attrs (§3), and
  the solar-variable units (§2, only ever available as normals) are all blocked on choosing that
  mechanism. **No normals package was downloaded — there was nothing on the web service to download.**

**Doc-vs-live discrepancies confirmed while reading the PDF** (the live service outranks the PDF per
requirements §0 precedence; recording them so the requirements can be corrected):
- The PDF calls the releaseDate output **"tab-delimited"**; the live service returns
  **space-delimited** text (verified 2026-08-27 — the response contains no tab characters). Split on
  whitespace, or use `?json=true`.
- The PDF says releaseDate returns **"an unpopulated line"** for grids older than April 2014; the
  live service returned a **populated row** for 2010-06-15 (see §4). Live wins.
- The PDF writes the releaseDate path with a **double slash** (`releaseDate//<region>`); a single
  slash works live and is what the probe uses. Likely a doc typo.

**Finding, continued (2026-08-27; the FTP/HTTPS normals mirror and package contents).** Normals are
served over anonymous FTP at `prism.oregonstate.edu`, mirrored over HTTPS at
`data.prism.oregonstate.edu` — a static file server, so plain HTTPS GET works (no FTP client needed)
and the twice-per-day web-service rate limit does not apply here (still paced and identified via
`_common.fetch_static`). Confirmed against the FTP PDF (last updated 26 Mar 2025, in effect since the
old FTP tree was retired 30 Sep 2025) and by walking the live tree. **(Superseded by the FTP transport
decision, §5 below: the library now fetches normals over FTP like every other file, with this HTTPS
mirror as the fallback — requirements §2 and F8. This probe used HTTPS only because it predated that
decision.)**

**Path and filename.**
```
https://data.prism.oregonstate.edu/normals/<region>/<res>/<variable>/<timestep>/
    prism_<var>_<region>_<resToken>_<period>_avg_30y.zip
```
- `<region>`: `us` (CONUS). `ak` exists as a directory; `hi`/`pr` are future.
- `<res>`: `4km` and `800m` for CONUS. `<resToken>` in the filename is `25m` (4km) / `30s` (800m),
  the same filename tokens as time-series.
- `<timestep>`: `daily` or `monthly`. **There is no `annual` directory** — the annual normal is the
  bare-year file inside `monthly/`.
- `<period>` uses **2020 as a placeholder year**: daily `2020MMDD` (e.g. `20200501`), monthly
  `2020MM` (e.g. `202005`), annual `2020`. Daily has 366 files (2020 is a leap year, so Feb 29 is
  present). **This corrects the requirements' "keyed by month or day, not a calendar date" — the
  token is a full 2020 date, suffixed `_avg_30y`.**

**Package contents** (downloaded tmin at 4km — monthly `202005`, daily `20200501`, annual `2020`).
The same COG grid package as time-series, with these differences:
- **`.stn.csv` is present only in the monthly-month normal** (19,485 station rows — a station list,
  no values). The **daily and annual normals have no `.stn.csv`** (6 files, not 7). The station list
  travels with the monthly normal, not the daily or annual.
- **No `PRISM_DATASET_RELEASE_NUMBER`, no grid count, and no releaseDate entry.** Normals are static,
  so the version-service machinery does not apply — confirms the version-awareness work (F4) is
  time-series only.
- **`PRISM_DATASET_TYPE` is a compound, two-part token — not the bare `"normals"` the requirements
  assumed.** Monthly and annual: `an91/r2207h, normals/9120.b`; daily: `prism_current/D2,
  normals/9120.b`. The first segment varies by timestep; the common `normals/9120.b` segment marks a
  1991-2020 normal (`9120` = the period). Store verbatim; derive "this is a normal" from the
  `normals/` segment.
- **`PRISM_DATASET_VERSION`**: `M5` for the monthly/annual family, `D1` for daily — a candidate for
  the `prism_normals_version` provenance attr.
- **The normals period (1991-2020) is not a clean `.info.txt` field.** Read it from the `.xml`
  `<timeperd>` (`begdate 19910101`, `enddate 20201231`), or from the `9120` code in the dataset type.
  So `prism_normals_period` is derived from the `.xml`, not a simple key.
- **Units** confirmed `Degrees C` in the `.xml` (`<attrunit>`) for tmin.
- **Normals do get revised.** The `.xml` `<supplinf>` says these 2024 normals *"supersede the
  1991-2020 normals released in December 2022"* (a few West Coast grid cells revised). So a normal is
  static within a release, but PRISM re-releases a new vintage occasionally — provenance should record
  the version and create date so a superseding release is detectable. (This monthly tmin normal:
  create date 2024-01-09, version M5.)

**800m verification and the solar variables (2026-08-27).** Downloaded a `tmin` control and a
`soltotal` solar normal, both at 800m monthly, to check the claims above across resolution and to
read the solar units.
- **The 800m `tmin` control confirms the structure holds across resolution.** Same compound type
  `an91/r2207h, normals/9120.b`, same version `M5`, no grid-count/release fields, `.stn.csv` present
  (the same 19,485-station list as 4km). Differences are resolution-only: **57.6 MB** vs 2.9 MB, and
  the 800m package is the **native model output** — its `.info.txt` has no upscaling remark, whereas
  the 4km one carries the Gaussian-filter remark because 4km is upscaled from the 800m source.
- **All four solar-variable units, verified live** (each 800m monthly; all share dataset_type
  `an81/r2103h`, version `M3`, an older 2021 vintage than the temperature normals):
  - `soltotal` — total global shortwave radiation on a horizontal plane — **`MJm-2day-1`**
    (MJ m⁻² day⁻¹), range 0–35.
  - `solclear` — total clear-sky global shortwave radiation on a horizontal plane —
    **`MJm-2day-1`**, range 0–35.
  - `solslope` — total global shortwave radiation on a sloped ground surface — **`MJm-2day-1`**,
    range 0–35.
  - `soltrans` — mean effective cloud transmittance — unit attribute **`none`** (unitless),
    range 0–1; described as a *monthly mean*, not a daily total like the other three.

  This confirms every solar-unit guess in the requirements: MJ m⁻² day⁻¹ for the three radiation
  variables, unitless 0–1 for transmittance.
- **Solar breaks the normals-marker assumption — this is why the control mattered.** `soltotal`'s
  `PRISM_DATASET_TYPE` is `an81/r2103h`, a single token with **no `normals/9120.b` segment**. It is
  an older vintage (version `M3`, created 2021, code 16.1-2021) than the temperature normals (M5,
  2023–2024). So **`PRISM_DATASET_TYPE` cannot be used to detect a normal** — the reliable markers are
  the `_avg_30y` filename suffix and the `/normals/` path. Solar is **monthly-only** (no daily
  timestep folder). Solar `.stn.csv` present (7,208 rows — fewer input stations than temperature).

**Conclusion — the normals probe is complete.** Normals come from the FTP/HTTPS mirror, deliver the
same COG grid package as time-series (minus the version-service fields, and with `.stn.csv` present
only on the monthly normals — at both 4km and 800m — and absent from daily and annual), are static
within a vintage, and carry their own version/period in the package metadata (read, don't
synthesize). All four solar-variable units are verified live. The probe has no loose ends.

---

## 4. Version signals and the provisional/stable threshold — requirements §2 (Version signal)

**Question.** Confirm the two version services (`releaseDate` and `gridCount`) and the threshold the
provisional/stable rule rests on: that the grid count tops out at 8 daily / 7 monthly and stops
there, and that the release date stops advancing at the same point. Verify the syntax caveats too —
`releaseDate` uses a single slash, and `gridCount` omits the resolution segment. Then pin the
operational rule and the `provisional_boundary` cutoff to whatever the service actually does.

**Already observed (probe #0, 2026-08-27):** the in-package `PRISM_DATASET_RELEASE_NUMBER` was
**8** for 2025-03-09 and **9** for 2024-07-15 — above the "max 8 daily" the requirements assume.
This probe must settle whether the package's release number and the `gridCount` service value are
the same counter (and if so, what the true maximum is) before any stable/provisional rule keys on
"the grid count is maxed."

**Status.** The gridCount half was answered 2026-08-27 by reading the cached grids against the
gridCount service (via `probe_version_signals.py`). The releaseDate service and the boundary walk
were answered 2026-08-27 by `probe_release_date.py` (see the second finding below). Still open: a
grid-download double-check that reads `.info.txt` on a stable and a provisional grid to confirm the
derived rule against the real packages.

**Finding (2026-08-27; 64 cached grids across 2024–2025 vs the gridCount service).** The gridCount
service and the in-package release number are **different counters**.
- The **gridCount service returned 8 for all 64 grids** — every season, both years. So for these
  stable grids gridCount sits at 8, the documented daily maximum. This supports keying a
  stable/provisional rule on the *service* gridCount reaching 8.
- The in-package **`PRISM_DATASET_RELEASE_NUMBER` disagreed in 5 of 64**: it was **9** for
  `tmin 2024-07-15` (service said 8), and **absent entirely** from some grids (`tmin 2024-03-15`,
  `2024-05-15`, whose `.info.txt` carries an older `PRISM_CODE_VERSION` 16.1-2022… and simply has no
  release-number line).
- **Conclusion:** take the update number (1–8) from the **gridCount service**, not from the
  package's `PRISM_DATASET_RELEASE_NUMBER` — the package field can exceed 8 and is missing from some
  grids. *(This reverses the probe #0 note that the in-package number could save a gridCount call —
  it can't be trusted for that.)*
- **Reconfirmed 2026-08-27** by re-running `probe_version_signals.py` over the current cache (63
  grids). The **gridCount service read 8 for every grid** — never 9. The only 9 anywhere is the
  package field on `tmin 2024-07-15`; four more grids (`tmax`/`tmin` 2024-03-15 and 2024-05-15) have
  no package release-number line at all. So the sole "9" is in-package, not the service.
**Finding (2026-08-27; the releaseDate service and a full boundary walk, via
`probe_release_date.py`).** Metadata calls only — no grids downloaded, no download budget spent.

**How the service answers.**
- **Path.** `…/get/releaseDate/<region>/<res>/<element>/<date>` for one date;
  append `/<date2>` for a range; append `?json=true` for JSON. It carries a `<res>` segment
  (unlike gridCount). Single slashes throughout; the range's two dates are joined by one slash.
  Every form worked as written.
- **Wire format — two corrections to §2.** The non-JSON body is **space-delimited, not
  tab-delimited**: one record per line, five positional fields in this order —
  `data_date  release_date  element  grid_count  data_url`. Example:
  `2020-06-15 2024-12-17 tmax 8 https://…/us/4km/tmax/20200615`. The **JSON form is a positional
  array, not an object with named keys**: `["2020-06-15","2024-12-17","tmax","8","https://…"]`, and
  a range is a list of such arrays. So a parser reads by position, not by field name.
- **The "empty before April 2014" claim in §2 is wrong.** A 2010-06-15 request returned a full row
  (`2010-06-15 2024-12-18 tmax 8 …`), not an empty line. Old dates are populated; their release
  date is a bulk-reprocess timestamp (2010 and 2020 grids both read Dec 2024). Drop the
  "populated April 2014 forward only; older → empty" language.
- **A range past the last available date is refused, not truncated.** A range ending 2026-08-27
  returned a 200 whose body read `Invalid date: 20260827 / Valid day ranges for the given month are
  1 to 26` — so the newest available tmax date was **2026-08-26**, a ~1-day publication lag, and the
  caller must cap a range to the last available day (the probe now discovers that cap from this
  message and retries).

**Correction (2026-09-02): the refusal has three shapes, not one.** The observation above is right
but incomplete, and the gap was a live bug. Which shape comes back depends on how far past the
newest published grid the requested end falls — and each one names the valid range only for the
level that was wrong:

| requested end | body |
| --- | --- |
| `20260902` | `Invalid date: 20260902` / `Valid day ranges for the given month are 1 to 1` |
| `20261001` | `Invalid date: 20261001` / `Valid month ranges for the given year are 1 to 9` |
| `20270115` | `Invalid date: 20270115` / `Valid year ranges are 1981 to 2026` |

So capping the year still leaves the month unknown, and capping the month still leaves the day
unknown. A caller has to re-ask after each correction rather than treating one as enough; the ladder
converges in at most three, because the service names the valid range at every level.

**Why it mattered.** `provisional_boundary` asks for a 420-day range ending *today*, and only the
day form was handled. For the first day or two of every month PRISM has published nothing in the new
month, so the **month** form comes back, the pattern misses, and the walk returns no records — which
is indistinguishable from "no stable grids exist". It then heals itself once a day is published, so
it fails around the 1st of each month and passes every run in between. Reported by a downstream
integrator on 1 September 2026 as an apparent metadata outage; the service was answering in ~230 ms
throughout.

**The boundary walk (data date → grid count, as observed on 2026-08-27).** One releaseDate range
per month across 2026 gave a clean monotonic staircase:

| data date | grid count |
| --- | --- |
| Jan 2026 | 8 |
| Feb 2026 | 7 |
| Mar 2026 | 6 |
| Apr 2026 | 5 |
| May 2026 | 4 |
| Jun 2026 | 3 |
| Jul 2026 – Aug 22 | 2 |
| Aug 23 – Aug 26 | 1 |

So the grid count is essentially **a monthly counter of a date's age**: `count ≈ min(8, months_old
+ 1)`, incremented by a monthly reprocessing pass, reaching the maximum of 8 at **~7 months old**,
then stopping. The **gridCount service agreed** with the count in the releaseDate row (8 for
2020-06-15; 2 for 2026-08-13).

**The release date moves in two regimes** — and this is the part the grid count alone does not
capture:
- **Recent grids** (roughly the last month, here ≈ Jul 27 onward) get a **daily provisional
  release**: the release date is about `data_date + 5 days` and advances every day (e.g. data
  2026-08-13 → release 2026-08-18; data 2026-08-22 → release 2026-08-27).
- **Older grids** are stamped with a **monthly batch date** (2026-07-19, 2026-07-31 in this
  snapshot). Even the count-8 January grids carry 2026-07-31 — the most recent monthly batch
  re-released them. Long-stable grids (2010, 2020) carry an older bulk-reprocess date (Dec 2024).
  So a grid's release date can still change *after* its count has maxed, when a bulk reprocess
  touches it — exactly the "even nominally stable grids can move" risk §2 warns about.

**Derived rule (proposed — pending the grid-download double-check).**
- **Provisional vs stable is the grid count.** count < 8 (daily) → provisional, still in the
  monthly climb and subject to change; count = 8 → stable. This is cleaner and more reliable than
  §2's three-part "count maxed AND older than six months AND release date settled" — the count
  already encodes the age, and it maxes at ~7 months, so a hardcoded six-month window would
  misclassify the Feb grids (six months old, count 7, still provisional).
- **The stable/provisional boundary date** (what the version-awareness requirement wants the
  library to expose) = **the newest data date currently at count 8** — 2026-01-31 as of today.
  Anything after it is provisional. One releaseDate range walk computes it exactly, so no six-month
  guess is hardcoded.
- **Cache staleness is the release date, separately.** To decide whether a *cached* grid's bytes
  are stale, compare its stored release date against the live releaseDate value; if it advanced,
  re-fetch — even at count 8. The count classifies; the release date detects a re-release. Both
  ride in the same releaseDate row, so one range call gets both for a whole season.

**Still to do (the double-check):** download a genuinely provisional recent grid (count 1–2) and a
stable one (count 8) and read their `.info.txt` — confirm the create date and dataset-type fields
line up with the service's release date and count, so the rule rests on the real packages and not
the services alone.

**Feeds back into requirements (flagged, not yet edited):** §2 version-signal facts (space- not
tab-delimited; JSON is a positional array; drop the "empty before April 2014" claim; simplify the
provisional/stable rule to key on grid count with the boundary queried, not a six-month window) and
the version-awareness requirement's `provisional_boundary` (define it as the newest count-8 data
date).

**Finding (2026-08-27; the grid-download double-check — two provisional grids read against the
rule).** Downloaded two recent provisional `tmax` grids (one download each) and checked their
packages against what the services reported.

- **`tmax 2026-08-26` (grid count 1).** Package `PRISM_DATASET_RELEASE_NUMBER: 1` — matches the
  service. Created 2026-08-27, which is the day after the data date (D+1); the releaseDate service
  gave the same release date, 2026-08-27. So version 1 is the D+1 release.
- **`tmax 2026-08-13` (grid count 2).** Package `PRISM_DATASET_RELEASE_NUMBER: 2` — matches the
  service. Created 2026-08-18, five days after the data date (D+5); the releaseDate service gave
  2026-08-18. A field absent from the count-1 grid appears here — `PRISM_DATASET_RELEASE_HISTORY:
  2026-08-14 03:39:00` — recording the earlier D+1 release. So the package keeps a release-history
  line once a grid has been re-released.
- **The package release number matches the service for both provisional grids.** So the drift
  recorded above (the 9 on `tmin 2024-07-15`, and the missing field on the 2024-03/05 grids) is a
  property of the **older `PRISM_CODE_VERSION` 16.1 vintages**; the current-code (16.2) packages
  carry a release number that agrees with the service. Take the count from the service regardless —
  it is the one counter that is uniform across vintages.

**The package `.xml` states the version schedule authoritatively — this closes the PLACEHOLDER the
requirements left on the provisional/stable rule.** The FGDC `<supplinf>` element reads: *"A total
of eight versions of a daily grid are released over a six-month period: A first version the
following day (D+1), a second version four days later (D+5), and successive versions at
approximately the middle of the following six months. Monthly grid versions follow the same
progression, except no D+5 version, for a total of seven."* This matches the observed staircase
exactly: count 1 is the D+1 release, count 2 is the D+5 release, and counts 3–8 are the roughly
monthly batches (the 2026-07-19 / 2026-07-31 release dates in the walk above), reaching the maximum
of 8 at about six to seven months old.

**The `.xml` also states the day boundary in PRISM's own words (corroborates §1).** The same
`<supplinf>` reads: *"A day is defined as 1200 UTC-1200 UTC and labeled as the ending day (e.g., 5
January covers the period 1200 UTC 4 January - 1200 UTC 5 January)."* PRISM's metadata and the
empirical station finding now agree on the 12Z-ending-on-the-labeled-date convention.

**New `.info.txt` fields on current-code packages** (not present on the 2024–2025 vintages):
`PRISM_SOURCE_FILENAME` and `PRISM_SOURCE_CREATE_DATE` (the 800m source grid, replacing the older
single `PRISM_DATASET_FILENAME` source line), and `PRISM_DATASET_RELEASE_HISTORY` once a grid has
been re-released. Units are confirmed `Degrees C` in the `.xml`. Terms: `<useconst>` requires
acknowledgment of the PRISM Group and `<accconst>` reads "Access pursuant to license agreement" —
both bear on the still-open question of whether a real grid may be committed as a test fixture.

---

## 5. FTP as a grid transport — PR #1 review (the "Follow-up: FTP transport" comment)

**Question.** The requirements' §5–§6 architecture (mandatory cache, refusal memory, 2-second
pacing, serial-by-default) is derived entirely from the HTTP web service's twice-per-file-per-
Pacific-day rate limit. PRISM also serves the same grids over anonymous FTP at
`prism.oregonstate.edu`, where no per-file cap is documented. If grids can come over FTP, most of
that architecture becomes optional. Four things had to be checked: (1) anonymous login works;
(2) passive-mode data connections work — the step a cloud egress firewall tends to block; (3) the
directory tree and its exact path tokens; (4) whether one control connection survives many
sequential `RETR`s (FTP has no bulk/directory download, so a year is one `RETR` per file).

**Probe.** `probe_ftp.py` — anonymous `ftplib` against `prism.oregonstate.edu`, passive mode,
paced and identified like the HTTP probes, no retry into a failure. Same script is meant to be run
from inside the Azure Container Apps job, which is the only place question (2) is truly decided.

**Status.** Complete. Run 2026-08-28 from a workstation network — (1), (3), (4) answered, a grid
fetched and verified byte-for-byte against the HTTP package — and the decisive question (2) answered
2026-08-29 from inside the deployed Azure Container Apps job (the environment the library will run in).
**All four pass; FTP is the transport.** The requirements were rewritten to match the same day (§2,
§5, §6, F1/F2/F5/F6/§7; the transport decision is recorded in §9).

**Finding (2026-08-28).**

- **Anonymous login works.** Banner `220 ... FTP server ready`; `anonymous` login accepted with a
  role-address password. Passive-mode `LIST` returned data on every directory — so passive data
  connections are **not** blocked from a normal network. (The ACA job is the case that still matters.)
- **The tree, confirmed to the file.** Root holds `time_series/`, `normals/`, `prior_versions/`,
  `map_graphics/`, plus `PRISM_datasets.pdf` and `readme.txt`. A daily time-series grid lives at:

  ```
  /time_series/us/an/4km/tmax/daily/2025/prism_tmax_us_25m_20250101.zip
  ```

  The tokens, in order: `time_series / us / <an|lt> / <res> / <variable> / <daily|monthly> / <year>`.
  Two things worth pinning: the **`an`/`lt` split (modeled "AN" vs. long-term "LT") comes before
  resolution**, not after; and the **filename is identical to the HTTP one** — `prism_<var>_us_<res
  token>_<YYYYMMDD>.zip`, with `4km` written as `25m` (same token rule as §0). `4km/` holds
  `ppt, tmax, tmin, tmean, tdmean, vpdmax, vpdmin, soltotal, solslope` (the two solar variables that
  §3 found are 800m-only for *normals* do appear here at 4km for the AN time series).
- **A grid fetched over FTP is the identical package.** `RETR` of
  `prism_tmax_us_25m_20250101.zip` returned **3,196,483 bytes** — exactly the size in the directory
  listing — and unzipped to the **same seven files** as the HTTP grid-package table (§0): `.tif`,
  `.info.txt`, `.stn.csv`, `.xml`, `.prj`, `.stx`, `.tif.aux.xml`. So FTP delivers the same COG
  package, not a different product.
- **One control connection survived 200 sequential `RETR`s.** A hundreds-scale run
  (`PROBE_FTP_LONGEVITY=200`) issued 200 `RETR`s on a single control connection — each opening a
  fresh passive data connection — with four full 3 MB grid pulls interspersed (ops 50/100/150/200);
  every one succeeded, no drop or refusal. So reusing one connection across a full year of grids
  (~365 `RETR`s) looks viable; the ACA run should confirm it at that scale from inside the job.
- **What FTP cannot do — the boundary of the finding.** The metadata services (`releaseDate`,
  `gridCount`) are HTTP-only; they are queries, not files, and nothing in the FTP tree answers
  "what version / release date is this date at." So even under FTP-for-grids, **version signals and
  staleness checks stay on HTTP** (§4). And FTP has **no bulk/directory download** — dragging a
  folder is `LIST` + one `RETR` per file — so fetching a year costs one transfer per day either way;
  the only efficiency over HTTP is reusing the control connection.

**Resolved — the decisive test passed (2026-08-29).** Run from inside the deployed Azure Container
Apps job against the live service, the probe **connected, listed a full year (366 entries in
`time_series/us/an/800m/tmin/daily/2024`), and pulled 5 grids totalling 270 MB at ~21.8 MB/s**
(against ~9.9 MB/s from a laptop). Passive-mode data transfer — the one genuinely uncertain piece,
since passive FTP opens a second connection on a high port that a restrictive egress policy refuses —
is **not blocked**: 270 MB moved. One control connection carried the five sequential `RETR`s without
a per-file reset. Five files is polite, not exhaustive — it does not prove a connection survives
thousands of retrievals, or that PRISM tolerates sustained transfer — so a real backfill should ramp
up gradually rather than hammer (PRISM blocks by IP, and a shared cloud address widens the blast
radius). At ~21.8 MB/s a 300–600 GB archive is ~4–8 hours of transfer: a start-it-overnight job, not
an impossible one, and the constraint is wall-clock, not the two-per-day HTTP cap.

**Directory order — corrected from Azure too.** A path built from the documented PDF order
(`category / region / resolution / dataset / …`) returned `550 No such file or directory`; the live
server serves `category / region / dataset / resolution / …` — dataset `an`/`lt` **before**
resolution — matching the 2026-08-28 workstation walk. A `550` reads like a network failure rather
than a path bug, so `_endpoints` must be built from the live order, not the PDF (§2).

**Folded into requirements (2026-08-29).** §2 gains FTP as the primary grid source (with the
corrected tree order); §5 replaces the mandatory cache with a user-managed destination directory (the
rate limit stops being the architectural constraint); §6 sheds the rate-limit and refusal machinery
(both file paths are uncapped); F1/F2/F5/F6 and the illustrative API in §7 follow; the transport
decision is recorded in §9. The CLAUDE.md "download-and-cache only" boundary is reversed in the same
change, with the reversal and its reasoning recorded (§9 and CLAUDE.md).

**Conclusion — FTP is the grid transport.** Anonymous FTP delivers the byte-identical grid package,
reuses one control connection across many `RETR`s, and is reachable from the restrictive cloud egress
environment that gated the decision. Grids come over FTP; only the metadata services (`releaseDate`,
`gridCount`) stay on HTTP, since a directory tree cannot answer a version query. The one loose end is
sustained-transfer behaviour at backfill scale (hundreds to thousands of `RETR`s), to be learned
gradually during a real backfill rather than by a deliberate stress test that risks an IP block.

---

## 6. Does every grid ship the same station list? — the store's disk cost

**Question.** Every grid package carries a `.stn.csv`, a list of the weather stations behind that
grid. It is large: about 1.6 MB unpacked, roughly three times the size of a `.tif` that has been
cropped to a couple of counties. A downstream integrator proposed that the library store one copy
per destination instead of one per grid, on the grounds that the file is a national table and is
"essentially identical across dates."

That claim decides the design. If the list really is the same file every day, it carries no
per-date information, it is not evidence of any particular model run, and a long backfill — the
integrator's is around 32,900 grids — stores the same bytes tens of thousands of times for nothing.
If it changes, it is per-grid provenance and every copy has to stay.

Two other numbers were unknown and worth getting in the same run: what the package compresses to
(the store writes members out unpacked, so a destination holds the uncompressed list), and whether
PRISM offers any way to download a grid without its extra files.

**Probe.** `probe_station_list.py` — seven grids over **FTP**, the library's primary transport,
with the HTTPS mirror as fallback. One reused control connection, paced two seconds apart,
identified by a role address. Nothing was written to the repository; the grids were read in memory
and discarded, because PRISM's redistribution stance is unsettled. All seven arrived over FTP, and
every file digest matched an earlier run of the same probe against the HTTPS mirror — so the two
transports serve byte-identical files, corroborating the FTP finding above (§5).

**Status.** Run 2026-09-02. Both questions answered.

**Finding A (2026-09-02): the station list is different on every axis tested.**

| comparison | rows | rows |
| --- | --- | --- |
| adjacent days — `tmax` 4km 2024-06-15 vs 2024-06-16 | 26,570 | 26,566 |
| one year — vs 2023-06-15 | 26,570 | 13,754 |
| fourteen years — vs 2010-06-15 | 26,570 | 8,278 |
| forty-three years — vs 1981-06-15 | 26,570 | 3,466 |
| same day, different element — `tmin` 4km 2024-06-15 | 26,570 | 26,561 |
| same day, different resolution — `tmax` 800m 2024-06-15 | 26,570 | 26,570 (byte-identical) |

- **It changes from one day to the next.** The two June 2024 days are not the same file: 81
  stations appear only on the 15th, and 77 appear only on the 16th. So even neighbouring dates
  carry different lists.
- **It changes between elements on the same day.** The `tmin` list for 2024-06-15 holds 26,561
  stations, and `tmax` lists 483 that `tmin` does not.
- **It grows nearly eightfold across the record** — 3,466 stations in 1981 against 26,570 in 2024.
  That is the US observing network being built out over four decades. A 1981 grid could not have
  been modeled from a list of stations that mostly did not exist yet.
- **Only resolution makes no difference.** The 800m and 4km packages for the same day and element
  ship the identical file. This is consistent with §0's note that the 4km grid is upscaled from the
  800m one.

**So the `.stn.csv` is per-grid provenance.** It records which stations were available to that
day's model run for that element. It is exactly the kind of evidence the "never discard the
ancillary files" rule protects, and there is no single copy to store in its place.

This also reconciles two earlier measurements that looked contradictory. §0 recorded 27,426 rows
for `tmax` 4km on 2025-03-09; the integrator measured 27,180 for `tmax` 800m on 2026-04-01. Both
are right for their dates. The resolution difference was not the cause, because resolution makes no
difference.

**Finding B (2026-09-02): what the package compresses to.**

| grid | `.stn.csv` unpacked | zipped | ratio | package unpacked | package served |
| --- | --- | --- | --- | --- | --- |
| `tmax` 4km 2024-06-15 | 1,650,199 | 629,520 | 2.6x | 4,237,608 | 3,129,965 |
| `tmax` 4km 1981-06-15 | 203,428 | 72,770 | 2.8x | 2,408,690 | 2,226,608 |
| `tmax` 800m 2024-06-15 | 1,650,199 | 629,520 | 2.6x | 53,912,816 | 51,718,100 |

- **The station list compresses about 2.6 times.** It is repetitive text, so this is unsurprising,
  but 2.6x is well short of the order-of-magnitude someone might assume.
- **The whole package compresses only about 1.35 times**, because the `.tif` is a COG and is
  already compressed. Almost all of the recoverable space is in the station list.
- **The ratio of list to grid depends entirely on the crop.** In an uncropped 800m package the
  station list is about 3% of 53.9 MB. The store crops the `.tif` but keeps the extra files at
  their full national extent, so the tighter a user crops, the larger the station list looms next
  to the grid it describes. A two-county crop is close to the worst case.

**Finding C (2026-09-02): PRISM offers no grid without its extra files.** A directory listing of
one year in the tree (`time_series/us/an/800m/tmax/daily/2025/`) returned nothing but `.zip` files,
one per date — 362 of them, plus the parent link and the server's own column-sort links. There is
no second product, no per-file selection, and no way to ask for the `.tif` alone. So the **transfer** cost of the station lists is fixed no matter what the
library does. Only **disk** is a lever: store them compressed, or let a caller choose not to keep
them.

**Feeds back into (flagged, not yet edited).** `docs/requirements.md` — the store section, on how
package members are held on disk, and the deferred-work list. `docs/design.md` — the `_store`
section, which describes writing members out unpacked. `CLAUDE.md` — the rule against discarding
the ancillary files, which this finding supports rather than weakens, and which needs a line
saying the station list is per-date evidence. Those edits belong to the change that acts on this,
not to the probe.

---

## 7. Does PRISM's daily record have gaps? — the premise under `GridUnavailable`

**Question.** `docs/requirements.md` gave the error case for a fetch as "a future date, **or a
gap in PRISM's record**". That was written at the start of the project and never checked, and a
lot rests on it: the `GridUnavailable` error, the decision to collect gaps across a range rather
than abort (`design.md`), and a downstream consumer's plan to impute missing days.

It is cheap to settle. PRISM serves one `.zip` per date in a per-year directory, so enumerating a
year's listing and differencing it against the calendar answers it outright — no sampling.

**Probe.** `probe_record_completeness.py`, 2026-09-02. Directory listings only; no grid
downloaded over either transport, so it spends nothing against the download budget. Paced at
0.4 s between requests anyway — PRISM blocks by IP, and 261 listings in a burst is not how to be
a good guest.

**Finding: there are no gaps. 29,218 element-days checked, every one served.**

| sweep | coverage | result |
| --- | --- | --- |
| A | `tmax` 800m, **every year 1981–2025** | 16,436 of 16,436 days served |
| B | all seven elements — `tmin`, `tmax`, `tmean`, `tdmean`, `ppt`, `vpdmin`, `vpdmax` — at 1981, 1995, 2005, 2015, 2024 | 12,782 of 12,782 element-days served |
| C | `tmax` 800m, 1980 (before the record) | no directory — HTTP 404 |

Sweep A is the strong claim: not "we looked at some years" but every day of the entire daily
record for one element, enumerated and differenced against the calendar. Sweep B shows the result
is not a property of `tmax` alone. Leap years are included and correct (366 in 2024).

Spot-checks elsewhere agree: `tmax` at 4km for 2005 is complete, and 2026 listed 244 files on
2026-09-02 — day 245 of the year, so complete through yesterday, which is the ~1-day publication
lag §4 already recorded.

**What this falsifies.** "A gap in PRISM's record" is not a condition that occurs. For a date
that is in range and already published, PRISM has the grid. So a `550`/`404` from the file tree
means one of three other things:

1. **The date is not published yet** — today, or a future date. Real, and recurring daily, but
   "not yet" rather than "never": the same request succeeds tomorrow.
2. **The request was built wrong** — an element, region, resolution or dataset combination PRISM
   does not serve. Permanent, but it is a bug in the caller or in us, not a property of the data.
3. **The file tree or the mirror is at fault** — including the case where FTP fails transiently,
   `_LiveFetcher.grid` falls back to the HTTPS mirror, and the mirror is incomplete or lagging.
   Not observed, but it is the only remaining way a grid PRISM has reads as absent.

None of those is "PRISM never published this day". Note that (1) and (3) are both closer to
*transient* than to permanent, which is the opposite of how `GridUnavailable` is classified.

**Before the record** is a separate, already-handled thing: 1980 has no directory at all, and
`DateOutOfRange` covers daily before 1981 and monthly/annual before 1895.

**Feeds back into.** `requirements.md`'s error-behaviour clause (corrected in the same change as
this finding), `GridUnavailable`'s docstring, and an open design question in `todo.md` about what
the error should be called and whether it should be permanent. The behaviour is unchanged for
now — this finding removes a false premise; it does not decide the redesign.
