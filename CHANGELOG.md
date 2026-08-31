# Changelog

All notable changes to prism-climate are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and releases follow semantic versioning
with one project-specific rule:

> **Numerical-change policy.** Any change that can alter numerical output — including a change
> to which PRISM grid *vintage* the cache serves — is a **minor** release at minimum, never a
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
- Module-level `fetch_normals` fetches 30-year normals into their own destination. A destination is
  now either time-series or normals (recorded as `kind` in the manifest); each refuses the other's
  fetch, so a normal's 2020 placeholder date can never stack onto a run of real dates.
- 118 tests pass.

### Changed numerics
- First implementation: the store now decides which grid *vintage* it serves. Because that changes
  a user's numbers with nothing in their code to show it, store-and-staleness behaviour is treated
  as numerical semantics from this point on (per the policy above).
