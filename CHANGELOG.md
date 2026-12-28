# Changelog

All notable changes to prism-climate are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and releases follow semantic versioning
with one project-specific rule:

> **Numerical-change policy.** Any change that can alter numerical output — including a change
> to which PRISM grid *vintage* the store serves — is a **minor** release at minimum, never a
> patch, and gets a dedicated `### Changed numerics` entry stating the magnitude and the
> conditions under which output differs. Pinned regression values are updated in the same commit.

The project stays on `0.x` deliberately: under semantic versioning, `0.x` permits breaking
changes in minor releases, which is the freedom we want until the API has been stress-tested by
a real project. A version number, once uploaded to PyPI, can never be reused — even after deletion.

## [Unreleased]

## [0.1.0]

The first release. The interface is not frozen: being `0.x`, a minor release may change it.

### Added

- **Fetching PRISM grids** with `fetch`: daily, monthly and annual grids of `ppt`, `tmin`, `tmax`,
  `tmean`, `tdmean`, `vpdmin` and `vpdmax`, over anonymous FTP with a plain-HTTPS mirror as an
  automatic fallback. Dates are given as a list or as a `start`/`end` range, and several variables
  can be fetched in one call. Requests are paced, identified, and retried with backoff.
- **30-year normals** (1991–2020) with `fetch_normals`, into a destination of their own.
- **A destination directory you control** (`Destination`, reopened with `open`), holding cropped
  grids, or whole grids with `geometry=None`, and a manifest. A repeated request is served from
  disk, not downloaded again.
- **Decoding to the data contract**: an `xarray.DataArray` with correct units, CRS, `NaN` for
  missing data, the day definition, and provenance that varies per date carried on the time axis.
  A date range can be read without loading the whole destination, and point time series are
  extracted by nearest cell.
- **Version awareness**: `Destination.release_info()` reports each stored grid's release date,
  grid count and whether it is provisional, without touching the network;
  `Destination.check_updates()` asks PRISM which stored grids have been re-released;
  `provisional_boundary` gives the current cutoff between stable and provisional grids.
- **`prism_climate.testing`**, synthetic PRISM packages for testing code built on this one, so no
  real PRISM grid needs committing.
- **Typed errors and warnings** under `PrismClimateError`, including `ReplaceWarning` when a
  re-fetch changes a stored grid's PRISM version, and `NotYetPublishedWarning` for a date PRISM
  has not published yet.
