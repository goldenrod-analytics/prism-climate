# Getting started with prism-climate

This walks through a first session with `prism-climate`: install it, fetch a PRISM grid for an area
(New Mexico), load it as an `xarray` object, plot it, pull a point time series, and check whether the
grid is final or still provisional. By the end you will have a directory of grids you can reopen
later and hand to any analysis that reads `xarray`.

`prism-climate` knows everything true about PRISM and nothing about any particular downstream
science. It fetches, stores, and decodes grids with enough provenance to reproduce a result later.
It never computes degree days or any other derived value — that stays in your own code.

## Install

```
pip install prism-climate
```

The package pulls in `xarray`, `rioxarray`/`rasterio` (which need GDAL), `shapely`, and `requests`;
FTP uses the standard library, so it adds no dependency. Until the first release lands on PyPI, install
from source:

```
pip install git+https://github.com/goldenrod-analytics/prism-climate
```

## The mental model

A **fetch defines a destination**: an area plus some dates, written to a directory you control.
Everything else reads from the handle that fetch returns.

- The directory is a plain folder of cropped grids and one `manifest.json`. You manage it — there is
  no eviction and no size limit. A repeated request is served from disk, not downloaded again.
- The **area is fixed on the first fetch** and inherited by every later one. A different area is a
  different destination.
- Grids come over PRISM's anonymous FTP (with an HTTPS mirror as an automatic fallback). Each fetch
  pulls a whole CONUS grid and crops it to your area as it lands, so a long date range is bound by
  bandwidth and disk, not by any rate limit. Pick the resolution deliberately: an 800m grid is about
  25 times the size of a 4km grid.
- **A larger area costs disk, not download time.** The whole grid comes down either way, so
  cropping to nine cells and cropping to the whole country take the same time per date. Measured at
  4km on 7 September 2026, a national grid took 2.4 seconds and 1.8 MB — what a nine-cell crop took
  too. This follows from the line above, and it is the opposite of what most people expect, so it
  is worth saying outright.

  Plan the area accordingly. Since the area is fixed on the first fetch, a destination cropped
  tightly to today's question cannot answer tomorrow's about somewhere else — you fetch the same
  dates again. If you might want a wider area later and have the disk, ask for it now.

## Fetch a grid

Give `fetch` a destination directory, an element, one or more dates, and a geometry. The geometry
can be a `shapely` object, a path to a GeoJSON file, or a GeoDataFrame.

```python
import prism_climate as pc
from shapely.geometry import box

# New Mexico (lon/lat, EPSG:4326)
area = box(-109.05, 31.33, -103.0, 37.0)

nm = pc.fetch(
    "~/prism/nm",
    element="tmin",
    dates="2024-05-01",
    geometry=area,
    res="4km",           # or "800m" — the native resolution, ~25x larger
)
```

`fetch` returns a **destination handle** — here named `nm` for the area it covers. It is a lightweight
pointer to the directory on disk, not the grid data itself: you download more grids *through* it and
load arrays *out of* it (below). Naming it after the area keeps it clear when you hold more than one.

`dates` takes a single date or a list (contiguous or scattered). For a contiguous stretch, pass
`start`/`end` instead and the range is expanded for you — for example
`pc.fetch(..., start="2024-05-01", end="2024-05-31")` fetches all of May. The timestep follows the
format: `start="2024-05-01"` expands daily, `"2024-05"` monthly, `"2024"` annually. Pass `dates` or
`start`/`end`, never both. Either way the store skips dates it already has, so a re-run resumes where
it left off. (We'll keep working with the single 2024-05-01 grid below; a full range appears later,
in the time-series section.)

## Keep the whole grid

If you want an archive rather than an answer to one question, pass `geometry=None` and the grid is
stored as PRISM serves it:

```python
us = pc.fetch(
    "~/prism/us",
    element="tmin",
    start="2024-05-01",
    end="2024-05-31",
    geometry=None,          # keep the grid as PRISM serves it
    res="4km",
)
```

This follows from the cost model above: the whole grid comes down either way, so a national archive
costs the same downloads as one cell and only more disk. One of these answers questions about places
nobody had thought of when it was fetched, where a destination cropped to nine cells answers exactly
those nine forever.

The alternative — a bounding box drawn around the country — is a number you have to look up, and if
it is slightly wrong the archive is trimmed at an edge and nothing says so. You would find out much
later, as a missing cell in some other analysis.

Saying `None` is also faster per grid, because there is no clip to a box that cannot remove a cell
and no re-encoding of a raster nothing has changed. What lands on disk is the file PRISM sent.

Such a destination has no area of its own, which shows up in three places:

```python
us.geometry                                   # None
us.to_dataarray("tmin", geometry=my_farms)    # crop on read instead — no stored extent to exceed
us.to_dataarray("tmin", mask="outside")       # raises: a mask needs a shape, so pass geometry= too
```

`geometry` is still required. `None` is something you say, not something you get by forgetting it.

## Load grids as xarray

`to_dataarray` returns one variable as a `(time, y, x)` array, cropped to the destination's extent,
with units, CRS, and provenance already attached:

```python
da = nm.to_dataarray("tmin")
```

Reading a long destination and only wanting part of it? Say so, and only those dates are opened:

```python
week  = nm.to_dataarray("tmin", start="2024-05-01", end="2024-05-07")
picks = nm.to_dataarray("tmin", dates=["20240501", "20240515"])
```

`dates` or `start`/`end`, never both — the same rule as `fetch`. Leave all three out and you get
the whole destination, which is what happens today.

**A date the destination does not hold is an error, not a shorter answer.** Asking for 150 days and
silently getting 149 is the kind of thing that shows up months later as a total that is slightly
wrong. If you do want whatever is there, say that:

```python
held = set(nm.dates(element="tmin"))
da = nm.to_dataarray("tmin", dates=[d for d in wanted if d in held])
```

```text
<xarray.DataArray 'tmin' (time: 1, y: 139, x: 147)> Size: 82kB
array([[[...]]], shape=(1, 139, 147), dtype=float32)
Coordinates:
  * time                      (time) datetime64[s] 8B 2024-05-01
    prism_release_date        (time) <U10 40B '2024-12-17'
    prism_grid_count          (time) int64 8B 8
    prism_provisional_cutoff  (time) <U10 40B '2026-01-31'
    prism_dataset_type        (time) <U10 40B 'an91/r2112'
    content_sha256            (time) <U64 256B 'd4a8e48165035e65b71c0f9a3e5d8247ac16b...
    fetch_datetime            (time) <U25 100B '2026-08-31T19:36:10+00:00'
  * y                         (y) float64 1kB 37.02 36.98 36.94 ... 31.35 31.31 31.27
  * x                         (x) float64 1kB -109.0 -109.0 -108.9 ... -103.0 -102.9
    spatial_ref               int64 8B 0
Attributes:
    units:                  degC
    prism_element:          tmin
    prism_region:           us
    prism_resolution:       4km
    day_definition:         24h ending 1200Z on the labeled date
    prism_day_definition:   24h ending 1200Z on the labeled date
    prism_climate_version:  0.1.0
```

Units are always set (never inferred), the CRS rides on the coordinates, and every provenance fact
is present — which PRISM version produced the grid, when you fetched it, and its content hash.
Facts that vary per date ride the `time` axis as coordinates, so you read them a date at a time
(`da.sel(time="2024-05-01")["prism_release_date"]`); the facts that describe the whole array stay
attributes. That holds for one date as for many, so nothing about the read changes with how many
dates you asked for.

## Asking for dates PRISM has not published yet

PRISM publishes about a day behind, so a range ending today reaches past the newest grid. Those
dates are skipped rather than fetched, with a warning saying how far PRISM has got:

```python
nm.fetch(element="tmin", start="2024-05-01", end=date.today())
# NotYetPublishedWarning: 1 of 32 requested tmin dates are not published yet and were
# skipped: 20240601. PRISM has published through 20240531. Re-run once they are out;
# the fetch resumes there.
```

Re-running picks them up once they exist — the fetch skips what is already on disk. Nothing is
raised, because a date that is not out yet is early rather than missing, and a daily job should
not take an exception every night for a normal condition.

## When PRISM will not serve a date


PRISM's daily record has no gaps — every date from 1981 onward is served, which we checked
rather than assumed (`probes/findings.md` §7). So this is rarer than it sounds: it means a
request built wrong, or a problem with PRISM's file tree. A fetch attempts every date you asked
for, stores everything it can, and raises once at the end naming what it could not get:

```python
try:
    nm.fetch(element=["tmin", "tmax"], start="2024-05-01", end="2024-09-30")
except pc.IncompleteFetch as gaps:
    for element, _region, _res, date in gaps.missing:
        print(f"no {element} grid for {date}")
```

By the time you catch it, every grid PRISM does have is already on disk — there is nothing left
to retry, and re-running the same call will skip what landed and re-attempt only the gaps.

It raises rather than returning quietly because what a hole means is yours to decide. A missing
day makes every cumulative sum after it wrong while each individual value still looks fine, so
whether to impute it, stop, or record it is a judgement this library cannot make for you.

A network failure is a different thing and still stops the fetch immediately — an outage is not
evidence that PRISM lacks a grid, and treating it as one would mark every remaining date absent.

So is a *run* of dates the tree will not serve. Five in a row stops the fetch, because with no
gaps in the record that is a fault rather than data — and finding out after 16,000 futile
requests helps nobody. Scattered absences are still collected and reported together.

## What the destination holds, and checking it is still intact

`dates()` lists the dates that are in there, as PRISM's own tokens:

```python
nm.dates(element="tmin")      # ['20240501', '20240502', ...]
nm.dates()                    # the same, unioned across every variable stored
```

It reads the manifest, so it costs nothing and touches no network. The tokens are the form every
date argument accepts, which is the point of it: you use this to decide what to ask for.

The directory holds the cropped `.tif` for each grid plus every file PRISM shipped alongside
it — the station roster, the FGDC metadata, the small GDAL sidecars — and one `manifest.json`.
Everything but the `.tif` is stored compressed, so the grid itself stays openable straight out
of the directory in QGIS or anything else that reads a GeoTIFF.

The roster (`.stn.csv`) is large: around 1.6 MB per grid, often several times the size of a
tightly cropped raster, because it is the national station list whatever area you asked for. It
is real provenance — it records which stations were available to that day's model run, and it
changes from day to day — so it is kept by default. For a long backfill where that adds up, you
can decline it:

```python
nm.fetch(element="tmin", start="1981-01-01", end="1981-12-31", keep_station_list=False)
```

The manifest records that you declined it, so a later reader can tell it was a choice rather
than a loss.

A destination you intend to read for years can check itself:

```python
issues = nm.verify()          # [] when every stored file still matches what was written
for issue in issues:
    print(issue.filename, issue.problem)   # "missing" or "changed"
```

This is separate from `content_sha256`, the provenance hash on each array. That one identifies
the file PRISM served, so it cannot tell you whether the copy on your disk is still sound —
a truncated file matches it perfectly. `verify()` answers that question instead. It reads only
from disk, and it is on demand rather than automatic, because re-hashing everything on every
read is a large cost for a rare event.

## See the grid

`prism-climate` doesn't draw plots — the array it hands back is a plain `xarray.DataArray`, so you
plot it with `xarray`'s own `.plot()` (which uses `matplotlib`):

```python
import matplotlib.pyplot as plt

nm.to_dataarray("tmin").isel(time=0).plot(cmap="viridis")
plt.show()
```

![PRISM tmin over New Mexico on 2024-05-01, 4km](img/getting-started-grid.png)

*Minimum temperature (°C) across New Mexico, 1 May 2024, from PRISM at 4 km. Data: PRISM Climate
Group, Oregon State University, https://prism.oregonstate.edu.* You can see the terrain — the cool
high country of the Sangre de Cristo and the western mountains against the warmer Rio Grande valley
and the southern desert.

## Masking to a boundary

The stored grid is the rectangle around your area. To follow a real boundary instead, mask on read —
this sets the cells outside the shape to `NaN` without shrinking the grid. We fetched New Mexico's
bounding box; here we mask to the state's outline. In practice you'd load a real boundary (a state
GeoJSON, or a `geopandas` geometry); to keep this snippet self-contained, `nm_outline` below is a
simplified New Mexico outline — the bounding box with the south-west bootheel and the south-east
corner cut out:

```python
import numpy as np
from shapely.geometry import Polygon

nm_outline = Polygon([
    (-109.05, 37.00), (-103.00, 37.00), (-103.00, 32.00),   # top and east edges
    (-106.62, 32.00), (-106.62, 31.78), (-108.21, 31.78),   # the south-east corner step
    (-108.21, 31.33), (-109.05, 31.33),                     # the bootheel
])

tmin_nm = nm.to_dataarray("tmin", geometry=nm_outline, mask="outside")

np.isfinite(nm.to_dataarray("tmin").values).sum()   # cells in the bounding box -> 19906
np.isfinite(tmin_nm.values).sum()                   # cells inside the outline  -> 17974
```

![tmin masked to the New Mexico outline](img/getting-started-mask.png)

The grid stays rectangular; the ~1,900 cells outside the outline — the bootheel notch and the
south-east corner — are now `NaN`. Pass `mask="inside"` instead to cut a hole. *Data: PRISM Climate
Group, Oregon State University.*

## Several variables

To work with more than one variable, fetch them together — `element` takes a list. Each variable is
a separate download (PRISM serves one per file), but that is one call, and each grid is stored as it
lands. Then `to_dataset` combines the stored variables into one `Dataset`:

```python
nm.fetch(element=["tmin", "tmax"], dates="2024-05-01")   # two downloads, one call
ds = nm.to_dataset(["tmin", "tmax"])
```

```text
<xarray.Dataset>
Dimensions:      (time: 1, y: 139, x: 147)
Coordinates:
  * time         (time) datetime64[s] 2024-05-01
  * x            (x) float64 -109.1 -109.0 ... -103.0 -103.0
  * y            (y) float64 37.04 37.0 ... 31.33 31.29
    spatial_ref  int64 0
Data variables:
    tmin         (time, y, x) float32 9.898 9.062 8.222 ... 14.55 14.93
    tmax         (time, y, x) float32 25.48 25.12 24.75 ... 36.51 36.42
Attributes:
    prism_region:           us
    prism_resolution:       4km
    day_definition:         24h ending 1200Z on the labeled date
    prism_day_definition:   24h ending 1200Z on the labeled date
    prism_climate_version:  0.1.0
```

![PRISM tmin and tmax over New Mexico, 2024-05-01](img/getting-started-tmin-tmax.png)

*PRISM tmin and tmax, New Mexico, 1 May 2024, 4km. Data: PRISM Climate Group, Oregon State
University.*

## Extract a point time series

Point extraction snaps to the nearest cell — it never interpolates a value PRISM did not model. Pass
one or more points; the result is `(time, point)` and keeps both your requested coordinate and the
cell centre it snapped to.

```python
series = nm.extract_points(
    [(-106.6, 35.1), (-106.3, 34.9)],
    element="tmin",
    ids=["ABQ", "EDG"],
)
```

```text
<xarray.DataArray 'tmin' (time: 1, point: 2)>
array([[9.4802, 1.7578]], dtype=float32)
Coordinates:
  * time           (time) datetime64[s] 2024-05-01
  * point          (point) object 'ABQ' 'EDG'
    requested_lon  (point) float64 -106.6 -106.3
    requested_lat  (point) float64 35.1 34.9
    cell_x         (point) float64 -106.6 -106.3
    cell_y         (point) float64 35.08 34.92
```

The result carries both your requested coordinate and the cell centre it snapped to. A point off the
grid comes back as `NaN` — but so does ocean, so its id is listed in the `points_outside_grid`
attribute to tell the two apart. (One point returns a flat `(time,)` series instead.)

## Plot a time series

One date is a single grid; to watch a value move through the year, fetch a range of dates and
extract a point. The result is a `(time,)` series `xarray` plots as a line:

```python
nm_monthly = pc.fetch("~/prism/nm-monthly", element="tmin",
                      start="2024-01", end="2024-12", geometry=area, res="4km")
tmin_abq = nm_monthly.extract_points([(-106.6, 35.1)], element="tmin", ids=["ABQ"])

tmin_abq.plot(marker="o")   # a (time,) series -> a line plot
```

```text
month:  2024-01  2024-02  2024-03  ...  2024-07  2024-08  ...  2024-11  2024-12
tmin :    -2.98    -0.40     2.39   ...    18.43    19.49   ...     0.06    -1.84   (degC)
```

![Monthly tmin at Albuquerque through 2024](img/getting-started-timeseries.png)

*Nearest-cell monthly tmin at Albuquerque, 2024, from PRISM at 4km — the seasonal cycle from a
January low near −3 °C to a midsummer high near 19 °C. Data: PRISM Climate Group, Oregon State
University.*

## Is a grid final or still provisional?

PRISM releases eight versions of a daily grid over about six months, then it stabilizes. A grid is
**provisional** while its grid count is below the maximum and **stable** once it reaches it — and even
a stable grid can be re-released by a bulk reprocess. When you fetch a grid, `prism-climate` records
its release date and grid count in the manifest, so you can read its version status back later
**without any network**.

`release_info()` reports that stored status for the grids you hold. To see the contrast, fetch an old
date and a recent one (a date about a week back is always still on the version climb):

```python
from datetime import date, timedelta

recent = (date.today() - timedelta(days=7)).isoformat()
nm.fetch(element="tmin", dates=recent)      # a recent, still-provisional grid

for r in nm.release_info():                 # reads the manifest — no network
    print(r)
```

```text
ReleaseInfo(element='tmax', data_date='20240501', release_date='2024-12-17',
            grid_count=8, provisional=False)
ReleaseInfo(element='tmin', data_date='20240501', release_date='2024-12-17',
            grid_count=8, provisional=False)
ReleaseInfo(element='tmin', data_date='20260824', release_date='2026-08-29',
            grid_count=2, provisional=True)   # values current as of writing
```

`release_info()` lists **every** grid you hold — both variables (`tmax` and `tmin` were fetched
earlier) and every stored date; pass `element="tmin"` to scope it. The May grids are **stable** (grid
count 8, `provisional=False`); the recent one is still **provisional** (only version 2 of 8). "Which
of my grids are provisional?" is then just a filter — still no network:

```python
[r.data_date for r in nm.release_info() if r.provisional]   # ['20260824']
```

`provisional_boundary` reports where the stable/provisional line sits at PRISM today — a queried
date rather than a fixed window (this one *does* ask PRISM):

```python
pc.provisional_boundary("tmin", res="4km")   # e.g. '2026-01-31' — newer dates are provisional
```

## Which of my stored grids need refreshing?

`release_info` tells you the version you *have*. To learn whether PRISM has released a **newer** one
since you fetched, `check_updates` re-checks against the service — this is the one call here that
touches the network:

```python
stale = nm.check_updates(element="tmin")             # keys PRISM has re-released; [] if all current
nm.fetch(element="tmin", dates=[k[3] for k in stale], replace=True)   # refresh only those
```

So the split is: `release_info()` reads what you've saved (offline, always available), and
`check_updates()` makes one ping to see what has changed at PRISM. You only pay for the network when
you actually ask "is there anything newer?"

Two warnings keep re-fetching honest. `replace=True` **overwrites** the stored grid; when it swaps in
a different PRISM vintage, `prism-climate` emits a `ReplaceWarning` naming the old and new release
dates, because that changes your numbers. And a plain `fetch` (`replace=False`) whose dates are *all*
already on disk emits an `AlreadyPresentWarning` — so if you meant to refresh but forgot
`replace=True`, you're told nothing was downloaded rather than assuming it updated.

## 30-year normals

Normals (the current 1991–2020 period) come from the same file tree, keyed by a **2020 placeholder
year**: a May monthly normal is `202005`, a daily one `20200501`, the annual `2020`. Because that
placeholder would otherwise stack onto a run of real dates, **normals live in their own destination**
— use the module-level `fetch_normals`, and pass one period or a list:

```python
nm_normals = pc.fetch_normals(
    "~/prism/nm-normals",
    element="tmin",
    timestep="monthly",
    period="202001",   # January; pass a list like [f"2020{m:02d}" for m in range(1, 13)] for all 12
    geometry=area,
    res="4km",
)
jan = nm_normals.to_dataarray("tmin")
```

```text
<xarray.DataArray 'tmin' (time: 1, y: 139, x: 147)>
array([[[-6.17, -6.25, ..., -7.34, -7.30],
        ...,
        [-1.57, -1.74, ..., -1.51, -1.55]]], dtype=float32)
Coordinates:
  * time  (time) datetime64[s] 2020-01-01
  * y     (y) float64 37.04 37.0 ... 31.33 31.29
  * x     (x) float64 -109.1 -109.0 ... -103.0 -103.0
Attributes:
    units:                  degC
    prism_element:          tmin
    prism_region:           us
    prism_resolution:       4km
    prism_normals_period:   1991-2020
    prism_normals_version:  M5
    prism_dataset_type:     an91/r2207h, normals/9120.b
    day_definition:         24h ending 1200Z on the labeled date
    prism_day_definition:   24h ending 1200Z on the labeled date
    fetch_datetime:         2026-08-31T19:36:14+00:00
    content_sha256:         895211268f0e9073...
    prism_climate_version:  0.1.0
```

A normal is a 30-year average, not a dated model run, so it carries `prism_normals_period` and
`prism_normals_version` in place of a release date and grid count, and its `time` label is the 2020
placeholder. A normals destination and a time-series destination are kept separate: each refuses the
other's fetch.

```python
jan.isel(time=0).plot(cmap="viridis")
```

![PRISM 30-year normal tmin for January over New Mexico](img/getting-started-normal.png)

*PRISM 30-year normal (1991–2020) tmin for January across New Mexico, 4km — the long-term average,
colder and smoother than any single year. Data: PRISM Climate Group, Oregon State University.*

## Reopen, extend, and prune

There is no session state. Reopen a destination later and you get the same handle a fetch returned —
reading the manifest touches no network.

```python
nm = pc.open("~/prism/nm")
nm.geometry                                  # the area this destination covers

nm.fetch(element="tmin", dates=["2024-05-22"])          # extend with more dates

nm.remove(dates=["2024-05-01"], elements=["tmin"])      # returns what it removed
nm.destroy()                                            # remove the whole directory
```

## Saving decoded outputs

`prism-climate` writes the fetched grid packages to your destination directory, but it does not wrap
`xarray`'s writers for the arrays it returns. Save those the usual way:

```python
da.to_netcdf("tmin_may.nc")
da.rio.to_raster("tmin_may.tif")
```

## Two things to keep in mind

- **The day boundary.** A PRISM day labeled `D` is the 24 hours ending at 12Z on `D` — roughly the
  local pre-dawn — so that grid is drawn mostly from the *previous* local calendar day's weather. The
  library records this convention and never shifts PRISM's date label; how you attribute the one-day
  offset is your call. It is stamped under two names with the same value: read `day_definition`,
  which names no source, unless you have code already reading `prism_day_definition` — that one is
  kept and is not going away.
- **Provenance is the point.** Every output carries which PRISM version produced it and which version
  of this package decoded it. That is what lets a changed answer later be explained rather than
  guessed at. The provenance survives cropping, masking, and point extraction.

## Where to go next

- The full specification is in [`docs/requirements.md`](requirements.md); the data contract shared
  with the sibling package `gddkit` is §3.
- How the code is organized is in [`docs/design.md`](design.md).
