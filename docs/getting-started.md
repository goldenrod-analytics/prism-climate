# Getting started with prism-climate

This walks through a first session with `prism-climate`: install it, fetch a few PRISM grids for a
small area, load them as `xarray` objects, pull a point time series, and check whether the grids are
final or still provisional. By the end you will have a directory of grids you can reopen later and
hand to any analysis that reads `xarray`.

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

## Fetch a few grids

Give `fetch` a destination directory, an element, some dates, and a geometry. The geometry can be a
`shapely` object, a path to a GeoJSON file, or a GeoDataFrame.

```python
import prism_climate as pc
from shapely.geometry import box

# a small box over central New Mexico (lon/lat, EPSG:4326)
area = box(-107.0, 34.5, -106.0, 35.5)

grids = pc.fetch(
    "~/prism/nm",
    element="tmin",
    dates=["2024-05-01", "2024-05-08", "2024-05-15"],
    geometry=area,
    res="800m",          # or "4km"
)
```

`dates` takes a single date or a list (contiguous or scattered). For a contiguous stretch, pass
`start`/`end` instead and the range is expanded for you. Either way the store skips dates it already
has, so a re-run resumes where it left off:

```python
grids.fetch(element="tmin", start="2024-05-16", end="2024-05-31")   # geometry is inherited
```

The timestep follows the format: `start="2024-05-01"` expands daily, `"2024-05"` monthly, `"2024"`
annually. Pass `dates` or `start`/`end`, never both.

## Load grids as xarray

`to_dataarray` returns one variable as a `(time, y, x)` array, cropped to the destination's extent:

```python
da = grids.to_dataarray("tmin")
da.dims          # ('time', 'y', 'x')
da.attrs["units"]                 # 'degC'  — always set, never inferred
da.attrs["prism_day_definition"]  # '24h ending 1200Z on the labeled date'
```

The stored grid is the rectangle around your area. To follow the geometry's real boundary instead,
mask on read — this sets the cells outside the shape to `NaN` without shrinking the grid:

```python
da = grids.to_dataarray("tmin", mask="outside")   # NaN outside the fetch area
da = grids.to_dataarray("tmin", geometry=lake, mask="inside")   # cut a hole
```

Several variables that share the grid come back as a `Dataset`. Fetch each element first (they are
separate downloads), then load them together:

```python
grids.fetch(element="tmax", dates=["2024-05-01", "2024-05-08", "2024-05-15"])
ds = grids.to_dataset(["tmin", "tmax"])
```

## Extract a point time series

Point extraction snaps to the nearest cell — it never interpolates a value PRISM did not model. Pass
one or more points; the result is `(time, point)` and keeps both your requested coordinate and the
cell centre it snapped to.

```python
series = grids.extract_points(
    [(-106.6, 35.1), (-106.3, 34.9)],
    element="tmin",
    ids=["ABQ", "EDG"],
)
series.dims                          # ('time', 'point')
series["cell_x"], series["cell_y"]   # the snapped cell centres
series.attrs["points_outside_grid"]  # ids of any points that fell off the grid
```

A point off the grid comes back as `NaN` — but so does ocean, so its id is listed in
`points_outside_grid` to tell the two apart.

## Is a grid final or still provisional?

PRISM releases eight versions of a daily grid over about six months, then it stabilizes. A grid is
**provisional** while its grid count is below the maximum and **stable** once it reaches it — and even
a stable grid can be re-released by a bulk reprocess. `prism-climate` reads this from PRISM's metadata
service, so you can check without downloading a grid.

```python
info = grids.release_info(element="tmin", start="2024-05-01", end="2024-05-31")
info[0].release_date    # when PRISM last reprocessed this date
info[0].grid_count      # 1–8
info[0].provisional     # True while still on the version climb

# where the stable/provisional boundary sits today (a queried date, not a fixed window)
cutoff = pc.provisional_boundary("tmin", res="800m")
```

Every grid also carries its release date, grid count, and the cutoff used to classify it in its
provenance attributes, so a stored `provisional` flag stays meaningful later.

## Which of my stored grids are out of date?

The two calls above ask about PRISM's *current* state. Two more ask about *your* stored grids, so
you can refresh only what needs it:

```python
# grids PRISM has re-released since you fetched them — one metadata call, no download
stale = grids.stale_grids(element="tmin")

# grids still provisional (grid count below the maximum) — read from the manifest, no network
provisional = grids.provisional_grids(element="tmin")
```

Both return the stored grids' keys, `(element, region, resolution, date)`. To refresh just the ones
PRISM has moved, pull the dates out and re-fetch them:

```python
dates = [key[3] for key in stale]
grids.fetch(element="tmin", dates=dates, replace=True)   # re-fetch only what changed
```

`stale_grids` compares each stored grid's release date against the live one; `provisional_grids`
reads the stored grid counts, so you can see which parts of an analysis rest on data that may still
move.

## 30-year normals

Normals (the current 1991–2020 period) come from the same file tree, keyed by a **2020 placeholder
year**: a May monthly normal is `202005`, a daily one `20200501`, the annual `2020`. Because that
placeholder would otherwise stack onto a run of real dates, **normals live in their own destination**
— use the module-level `fetch_normals`, and pass one period or a list:

```python
norm = pc.fetch_normals(
    "~/prism/nm-normals",
    element="tmin",
    timestep="monthly",
    period=[f"2020{m:02d}" for m in range(1, 13)],   # all twelve monthly normals
    geometry=area,
)
monthly = norm.to_dataarray("tmin")   # a (time, y, x) cube over the placeholder year
```

A normal is a 30-year average, not a dated model run, so it carries `prism_normals_period` and
`prism_normals_version` in place of a release date and grid count. A normals destination and a
time-series destination are kept separate: each refuses the other's fetch.

## Reopen, extend, and prune

There is no session state. Reopen a destination later and you get the same handle a fetch returned —
reading the manifest touches no network.

```python
grids = pc.open("~/prism/nm")
grids.geometry                                  # the area this destination covers

grids.fetch(element="tmin", dates=["2024-05-22"])          # extend with more dates

grids.remove(dates=["2024-05-01"], elements=["tmin"])      # returns what it removed
grids.destroy()                                            # remove the whole directory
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
