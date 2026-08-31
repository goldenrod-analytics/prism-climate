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
`start`/`end` instead and the range is expanded for you. Either way the store skips dates it already
has, so a re-run resumes where it left off:

```python
nm.fetch(element="tmin", start="2024-05-16", end="2024-05-31")   # geometry is inherited
```

The timestep follows the format: `start="2024-05-01"` expands daily, `"2024-05"` monthly, `"2024"`
annually. Pass `dates` or `start`/`end`, never both.

## Load grids as xarray

`to_dataarray` returns one variable as a `(time, y, x)` array, cropped to the destination's extent,
with units, CRS, and provenance already attached:

```python
da = nm.to_dataarray("tmin")
```

```text
<xarray.DataArray 'tmin' (time: 1, y: 139, x: 147)>
array([[[...]]], dtype=float32)
Coordinates:
  * time         (time) datetime64[s] 2024-05-01
  * y            (y) float64 37.04 37.0 36.96 ... 31.37 31.33 31.29
  * x            (x) float64 -109.1 -109.0 -109.0 ... -103.1 -103.0 -103.0
    spatial_ref  int64 0
Attributes:
    units:                     degC
    prism_element:             tmin
    prism_region:              us
    prism_resolution:          4km
    prism_release_date:        2024-12-17
    prism_grid_count:          8
    prism_provisional_cutoff:  2026-01-31
    prism_dataset_type:        an91/r2112
    prism_day_definition:      24h ending 1200Z on the labeled date
    fetch_datetime:            2026-08-31T19:36:10+00:00
    content_sha256:            d4a8e48165035e65...
    prism_climate_version:     0.1.0
```

Units are always set (never inferred), the CRS rides on the coordinates, and every provenance
attribute is present — which PRISM version produced the grid, when you fetched it, and its content
hash.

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
bounding box; here we mask to the state's actual outline (`nm_outline` is a shapely polygon, or a
GeoJSON of the state):

```python
import numpy as np

tmin_nm = nm.to_dataarray("tmin", geometry=nm_outline, mask="outside")

np.isfinite(nm.to_dataarray("tmin").values).sum()   # cells in the bounding box -> 19906
np.isfinite(tmin_nm.values).sum()                       # cells inside the outline  -> 17974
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
a stable grid can be re-released by a bulk reprocess. `prism-climate` reads this from PRISM's metadata
service, so you can check without downloading a grid.

`release_info()` reports the live version status of the grids you hold — one metadata call per
element, no grid download. To see the contrast, fetch an old date and a recent one (a date about a
week back is always still on the version climb):

```python
from datetime import date, timedelta

recent = (date.today() - timedelta(days=7)).isoformat()
nm.fetch(element="tmin", dates=recent)      # a recent, still-provisional grid

for r in nm.release_info():
    print(r)
```

```text
ReleaseInfo(element='tmin', data_date='2024-05-01', release_date='2024-12-17',
            grid_count=8, provisional=False, stale=False)
ReleaseInfo(element='tmin', data_date='2026-08-24', release_date='2026-08-29',
            grid_count=2, provisional=True,  stale=False)   # values current as of writing
```

The old grid is **stable** (grid count 8, `provisional=False`); the recent one is still
**provisional** (only version 2 of 8). `stale` is `True` when PRISM has re-released a grid since you
fetched it — here both are `False` because we just fetched them.

`release_info()` with no arguments covers the whole destination. Pass `element="tmin"` to scope it,
or `start`/`end` to ask PRISM about an explicit date range (which may include dates you have not
fetched — those come back with `stale=None`). And `provisional_boundary` reports where the
stable/provisional line sits today, a queried date rather than a fixed window:

```python
pc.provisional_boundary("tmin", res="4km")   # e.g. '2026-01-31' — newer dates are provisional
```

## Which of my stored grids need refreshing?

Because each record carries `provisional` and `stale` flags, "what should I re-fetch?" is a filter
over `release_info()`:

```python
stale = [r.data_date for r in nm.release_info() if r.stale]   # PRISM re-released these
nm.fetch(element="tmin", dates=stale, replace=True)           # re-fetch only what changed
```

There's also `provisional_grids`, which needs no network:

```python
nm.provisional_grids(element="tmin")   # [('tmin', 'us', '4km', '20260824')]
```

It answers a subtly different question, though. When you fetched a grid, PRISM's grid count for it
was recorded in the manifest (the count comes from the metadata service, not the grid file). So
`provisional_grids` reports **whether the version you hold on disk is a provisional one** — a fact
about your stored bytes, fixed at fetch, answerable from the manifest with no new call.
`release_info`, by contrast, asks PRISM for the **current** status. The two differ once PRISM
re-releases a grid: your stored copy is still the provisional version you downloaded (`stale=True`),
while `release_info` shows the date is now stable at PRISM.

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
    prism_resolution:       4km
    prism_normals_period:   1991-2020
    prism_normals_version:  M5
    prism_dataset_type:     an91/r2207h, normals/9120.b
    prism_day_definition:   24h ending 1200Z on the labeled date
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
  library records this convention in `prism_day_definition` and never shifts PRISM's date label; how
  you attribute the one-day offset is your call.
- **Provenance is the point.** Every output carries which PRISM version produced it and which version
  of this package decoded it. That is what lets a changed answer later be explained rather than
  guessed at. The provenance survives cropping, masking, and point extraction.

## Where to go next

- The full specification is in [`docs/requirements.md`](requirements.md); the data contract shared
  with the sibling package `gddkit` is §3.
- How the code is organized is in [`docs/design.md`](design.md).
