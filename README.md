# prism-climate

An **unofficial** Python client for [PRISM](https://prism.oregonstate.edu/) gridded climate
data (Oregon State University / NACSE). It fetches, stores, and normalizes PRISM grids into
documented [`xarray`](https://docs.xarray.dev/) objects — correct units, CRS, and enough
provenance to reproduce a result later — and does basic local spatial subsetting.

> **Not affiliated with or endorsed by Oregon State University or the PRISM Climate Group.**
> This is an independent client that fetches PRISM's files over anonymous FTP (with an HTTPS
> mirror as fallback) and reads its version metadata from the public web service. Your use of PRISM data
> through this package is subject to PRISM's own [terms of use](https://prism.oregonstate.edu/terms/),
> including their citation requirement (see [Citing PRISM](#citing-prism) below).

> **Status: pre-release.** The library is implemented and tested against synthetic fixtures; it has
> not yet had its first PyPI release. Being `0.x`, the API may still change. See
> [`docs/requirements.md`](https://github.com/goldenrod-analytics/prism-climate/blob/main/docs/requirements.md)
> for the full specification.

## Install

```
pip install prism-climate
```

Not yet published to PyPI. Until the first release, install from source:

```
pip install git+https://github.com/goldenrod-analytics/prism-climate
```

## Quickstart

```python
import prism_climate as pc
from shapely.geometry import box

# A fetch defines a destination: an area + dates, written to a directory you manage.
grids = pc.fetch(
    "~/prism/nm",
    element="tmin",
    dates=["2024-05-01", "2024-05-08", "2024-05-15"],
    geometry=box(-107.0, 34.5, -106.0, 35.5),  # shapely object, GeoJSON path, or GeoDataFrame
    res="800m",
)

# Load to the data contract: a (time, y, x) DataArray with units, CRS, and provenance.
da = pc.open("~/prism/nm").to_dataarray("tmin")  # reopen anytime; no session state
da.attrs["units"]  # 'degC' — always set, never inferred

# Or keep the grid as PRISM serves it, for an archive rather than one answer. Downloads cost
# per date and not per area, so this costs disk and no extra time.
us = pc.fetch(
    "~/prism/us", element="tmin", start="2024-05-01", end="2024-05-31", geometry=None, res="4km"
)

# Read part of a large destination: only the dates asked for are opened.
grids.dates(element="tmin")  # what is in there, from the manifest
week = grids.to_dataarray("tmin", start="2024-05-01", end="2024-05-08")

# A nearest-cell point series → (time, point). Costs one grid, whatever the archive holds.
series = grids.extract_points([(-106.6, 35.1)], element="tmin", ids=["ABQ"])

# Version status of the grids you hold — read from the manifest, no network.
info = grids.release_info(element="tmin")
```

A step-by-step walkthrough — masking, several variables, normals, and the version/staleness
services — is in
[`docs/getting-started.md`](https://github.com/goldenrod-analytics/prism-climate/blob/main/docs/getting-started.md).

## What it does

- Fetches PRISM daily / monthly / annual grids for `ppt`, `tmin`, `tmax`, `tmean`, `tdmean`,
  `vpdmin`, `vpdmax` over anonymous FTP, one grid per file, politely — with a plain-HTTPS mirror
  as an automatic fallback when FTP is unavailable.
- Fetches the 30-year normals (1991–2020) from the same file tree, at daily or monthly timestep.
- Decodes each grid into an `xarray.DataArray` with correct units, CRS, `NaN` for missing data,
  and provenance attributes (which PRISM version produced it).
- Tracks whether a grid is provisional or stable, using PRISM's release-date and grid-count
  services (the one thing it reads from the web service), so you can tell when a stored grid has
  been superseded.
- Writes grids to a destination directory you control, so a repeated request is served from disk,
  not re-downloaded.
- Crops to a bounding box or extracts a point time series, locally, after download.

## What it does *not* do

- **No degree-day or other agronomic math** — that is the sibling package `gddkit`.
- **No other data sources** (gridMET, Daymet, HRRR, URMA, …). PRISM only.
- **No forecasting, ensembles, or trend/analog modeling** — those belong in the application.
- **No zonal statistics, reprojection beyond a usable CRS, or plotting.**

## The data contract

`prism-climate` produces and `gddkit` consumes. The two packages never import each other; this
written contract is their only coupling, and it is reproduced identically in both READMEs.

- **Type:** `xarray.DataArray`. Dims `(time, y, x)` for grids; `(time,)` for a single extracted
  point, `(time, point)` for several points at once.
- **`units` attribute is required**, CF spelling (`degC` for temperature, `mm` for precipitation).
  `gddkit` raises on missing or mismatched units rather than guessing; `prism-climate` always
  sets it. PRISM serves °C and mm regardless of its map graphics; units are never inferred.
- **Missing data is `NaN`.** No sentinel, no fill, no interpolation — gap handling is the
  consumer's job.
- **CRS travels on the coordinates** (`rioxarray` conventions).
- **Provenance attributes pass through.** Every output array carries enough to reproduce it:

  | attribute | meaning |
  |---|---|
  | `units` | `"degC"` (or `"mm"`) |
  | `prism_element` | e.g. `"tmin"` |
  | `prism_region` | e.g. `"us"` |
  | `prism_resolution` | e.g. `"800m"` |
  | `prism_release_date` | when PRISM last reprocessed this grid |
  | `prism_grid_count` | PRISM update number, 1–8 |
  | `prism_provisional_cutoff` | the stable/provisional cutoff date when fetched (keeps the flag re-evaluable) |
  | `prism_dataset_type` | the `PRISM_DATASET_TYPE` token, verbatim (e.g. `"an91/r2112"` — a compound identifier, not an `AN`/`LT` flag) |
  | `day_definition` | `"24h ending 1200Z on the labeled date"` — **the name to read**; it names no source |
  | `prism_day_definition` | the same value under the older, prefixed name; kept, not deprecated |
  | `fetch_datetime` | UTC time this client retrieved it |
  | `content_sha256` | hash of the `.tif` as downloaded |
  | `prism_climate_version` | this package's version |

  `gddkit` carries these into its own output, so an accumulated result stays traceable to the
  exact grids that produced it.

- **Provenance that varies per date is a coordinate; the rest are attributes.**
  `prism_release_date`, `prism_grid_count`, `prism_provisional_cutoff`, `prism_dataset_type`,
  `content_sha256` and `fetch_datetime` ride the `time` axis and are read per date:
  `cube.sel(time=d)["prism_release_date"]`. This holds for **one date as for many** — a
  one-element coordinate is still a coordinate, so a consumer never branches on how many dates it
  asked for. The invariant facts (`units`, `prism_element`, `prism_region`, `prism_resolution`,
  `day_definition`, `prism_day_definition`, `prism_climate_version`) stay attributes. In a **`Dataset` of several
  variables** the per-date coordinates are **prefixed with the variable name**
  (`tmin_prism_release_date`, …), since a `Dataset` shares one coordinate namespace.
- **A version attribute may be absent, never a silent `None`.** If PRISM's metadata service is
  unreachable at fetch time, the grid is still delivered but `prism_release_date` /
  `prism_grid_count` / `prism_provisional_cutoff` are omitted (with a loud warning). Treat these three
  as *may be absent*. The same holds for a **cube** whose grids disagree, because the service was
  reachable for some dates and not others: the field is left off the whole cube rather than
  described for some dates and not others, again with a loud warning. `release_info()` still
  reports the stored value for each grid.

- **A generic core, and provenance that travels.** Two of the attributes above are the core a
  consumer must *read* to interpret the numbers: **`units`**, because a degree-day sum computed
  on °F is a different number, and **the day definition**, because a sum accumulated under a
  12Z-ending day and one accumulated under local midnight are different numbers with nothing in
  the array to tell them apart. The time axis is the third, and is structural. These are always
  present — the decoder raises rather than ship an array without them.

  Everything else is **source-specific provenance**. It travels with the data and `gddkit`
  carries it into its own output, but `gddkit` never interprets it. That is what lets the same
  consumer take a cube from a different source one day: it would carry different provenance and
  the same core. It also means the *absence* of any `prism_*` provenance field can never make an
  array unusable — which is the answer to the may-be-absent rule above.

  The day definition is stamped under **both** names, from one constant, so they cannot disagree.
  Read `day_definition`: a consumer that takes temperature from more than one source should not
  have to name PRISM in its own contract to find out where the day ends. `prism_day_definition`
  is the older name, is kept, and is not deprecated — nothing reading it has to change.

## Testing against it

If you are building something on top of `prism-climate`, `prism_climate.testing` gives you
synthetic PRISM packages to test against, so you neither fake at your own seam nor commit a
real PRISM grid:

```python
from prism_climate.testing import build_grid_zip, build_dataarray

grid = build_grid_zip(element="tmin", date="20250501", res="800m")
grid.content  # the .zip bytes, as PRISM would serve them

cube = build_dataarray(element="tmin", dates=["20250501", "20250502"])
```

`build_grid_zip` stands in for a download. `build_dataarray` returns a contract-shaped
`(time, y, x)` array built through the real decoder, so it cannot drift from what a fetch
actually produces — that is the one to test against if you consume the output rather than
the input.

## Citing PRISM

If you use PRISM data (including through this package), cite the PRISM Climate Group. See PRISM's
[terms of use](https://prism.oregonstate.edu/terms/) for the current wording. A typical citation:

> PRISM Climate Group, Oregon State University, https://prism.oregonstate.edu, data accessed
> *[date]*.

## Contributing & support

See [`CONTRIBUTING.md`](https://github.com/goldenrod-analytics/prism-climate/blob/main/CONTRIBUTING.md).
Maintained as time permits; issues triaged but not guaranteed, PRs welcome but review may be slow,
no SLA.

## License

[Apache-2.0](https://github.com/goldenrod-analytics/prism-climate/blob/main/LICENSE).
