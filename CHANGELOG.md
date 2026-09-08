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

### Added
- Initial repository skeleton: packaging (`pyproject.toml`), license, CI and publish workflows,
  pre-commit hooks, and contribution scaffolding.
- First working library, built inside-out behind the test-list gate (design.md §8):
  - `_endpoints` — FTP paths, HTTPS-mirror URLs, and metadata URLs, built from the corrected live
    tree order (dataset before resolution); validation raises on an unknown element, region, or
    resolution, with the specific "400m not yet served" message.
  - `_fetch` — `FtpTransport` (one reused control connection), `fetch_mirror` (HTTPS fallback),
    `fetch_metadata`, and releaseDate parsing; paced, identified, and retrying with backoff.
  - `_store` — a user-managed destination directory of cropped grids plus `manifest.json`;
    served-from-disk touches no network; staleness compares release dates.
  - `_package` — unzip and parse a grid package, keeping ancillary files and the verbatim
    `PRISM_DATASET_TYPE` token.
  - `_normalize` — decode a COG to the `(time, y, x)` contract with nodata read from the raster,
    units from a per-element map, and every provenance attribute.
  - `_subset` — bbox crop at fetch, polygon masking on read, and nearest-cell point extraction.
  - Public API: `fetch`, `open`, `provisional_boundary`, and the `Destination` handle.
- A synthetic fixture-package builder (`tests/fixtures.py`) so the transform layer is tested
  offline; **no real PRISM grid is committed**.
- `fetch` accepts a contiguous `start`/`end` range in addition to `dates` (a single date or a
  list) — exactly one of the two forms (F2).
- `fetch` accepts several variables in one call — `element` may be a list (e.g.
  `element=["tmin", "tmax"]`). Each variable is a separate download, stored as it succeeds, so a
  mid-fetch failure never loses the variables already on disk (design §7).
- Module-level `fetch_normals` fetches 30-year normals into their own destination. A destination is
  now either time-series or normals (recorded as `kind` in the manifest); each refuses the other's
  fetch, so a normal's 2020 placeholder date can never stack onto a run of real dates.
- Version awareness splits along the network boundary (F4/§5): `Destination.release_info()` reads the
  stored version metadata of the grids you hold — release date, grid count, and a `provisional` flag —
  straight from the manifest, **no network**; `Destination.check_updates()` makes one metadata call
  per element and returns the stored grids PRISM has re-released. So "which of my grids are
  provisional?" is the offline filter `[r for r in nm.release_info() if r.provisional]`, and "is
  there a newer version?" is `check_updates`. (There is no `stale_grids` or `provisional_grids`.)

- Two re-fetch warnings: `ReplaceWarning` when `replace=True` overwrites a stored grid with a
  different PRISM vintage (naming old → new release date, since that changes a user's numbers), and
  `AlreadyPresentWarning` when a `replace=False` fetch finds every requested grid already stored, so
  a caller who forgot `replace=True` isn't left thinking a refresh happened. `replace` stays an
  explicit opt-in — no interactive prompt (a library must not block automation).

### Fixed
- `to_dataset` no longer raises on a multi-date, multi-variable combination: per-date provenance
  coordinates are scoped by variable (e.g. `tmin_prism_release_date`) so they cannot collide.
- The provisional flag from `release_info` now uses the per-timestep maximum (7 for monthly, 8 for
  daily), so a stable monthly grid is no longer mislabeled provisional.
- `provisional_boundary` caps its releaseDate range to PRISM's newest available date (which PRISM
  names when it refuses a too-long range), instead of failing; the cutoff is computed once per fetch.
- Version metadata (release date, grid count, provisional cutoff) is best-effort but loud: if
  PRISM's metadata service is unavailable, the grid still downloads and is stored, a
  `ProvenanceWarning` fires, and the version fields are left absent — never a silent `None`, and a
  metadata outage never aborts a working download.
- A non-404 4xx from the mirror raises `PermanentError`, not `TransientError`.
- `extract_points` returns `(time,)` for a single point and `(time, point)` for several, matching
  the data contract.
- The test suite reads today from UTC, the way the library does, instead of from the machine's
  clock. Two tests failed between UTC midnight and local midnight in any zone west of Greenwich;
  they now pass everywhere. The library itself was correct throughout.

### Changed numerics
- First implementation: the store now decides which grid *vintage* it serves. Because that changes
  a user's numbers with nothing in their code to show it, store-and-staleness behaviour is treated
  as numerical semantics from this point on (per the policy above).
