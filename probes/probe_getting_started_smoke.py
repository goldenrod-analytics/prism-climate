"""Live guide-verification probe: run the getting-started guide against real PRISM.

This is a probe by *location* (it hits the live service, so it lives here — never in CI, never
shipped), but its job is to answer "does the finished library still behave the way
`docs/getting-started.md` shows?" It walks the guide's blocks in order and asserts the values the
guide prints, so a drift between the guide and reality — or a broken public-API path — fails loudly.
The offline counterpart, `tests/test_walkthrough.py`, checks the same workflow's shapes and
behaviour in CI against synthetic fixtures; this one checks the real numbers.

**Polite by design.** It fetches ~17 small **4km** grids (a single day, a monthly year, one normal)
over New Mexico, paced and identified by default. Do not scale it up — a rude load risks an IP block
that cuts off PRISM for everyone behind this address (this directory's README, requirements §6). Run
it by hand before a release, or after a PRISM format change.

Run:  uv run python probes/probe_getting_started_smoke.py
"""

from __future__ import annotations

import os
import tempfile
from datetime import date, timedelta

import numpy as np
from shapely.geometry import Polygon, box

import prism_climate as pc

AREA = box(-109.05, 31.33, -103.0, 37.0)  # New Mexico bounding box
# the simplified New Mexico outline the guide's mask counts correspond to
NM_OUTLINE = Polygon(
    [
        (-109.05, 37.00),
        (-103.00, 37.00),
        (-103.00, 32.00),
        (-106.62, 32.00),
        (-106.62, 31.78),
        (-108.21, 31.78),
        (-108.21, 31.33),
        (-109.05, 31.33),
    ]
)
OLD = "2024-05-01"  # a long-stable date (grid count 8)


def main() -> None:
    root = tempfile.mkdtemp(prefix="prism_guide_")

    # --- Fetch a grid + load (guide: units degC, release 2024-12-17, count 8, an91/r2112) ---
    nm = pc.fetch(os.path.join(root, "nm"), element="tmin", dates=OLD, geometry=AREA, res="4km")
    da = nm.to_dataarray("tmin")
    print("tmin grid:", da.dims, dict(da.sizes), "units", da.attrs["units"])
    assert da.dims == ("time", "y", "x")
    assert da.attrs["units"] == "degC"
    assert da.attrs["prism_release_date"] == "2024-12-17"
    assert da.attrs["prism_grid_count"] == 8
    assert da.attrs["prism_dataset_type"] == "an91/r2112"

    # --- Masking (guide: 19906 in the bbox, 17974 inside the outline) ----------------------
    full = int(np.isfinite(nm.to_dataarray("tmin").values).sum())
    masked = int(
        np.isfinite(nm.to_dataarray("tmin", geometry=NM_OUTLINE, mask="outside").values).sum()
    )
    print("mask counts:", full, masked)
    assert (full, masked) == (19906, 17974), "mask counts drifted from the guide"

    # --- Several variables (guide: tmin 9.898..., tmax 25.48...) ----------------------------
    nm.fetch(element=["tmin", "tmax"], dates=OLD)
    ds = nm.to_dataset(["tmin", "tmax"])
    assert set(ds.data_vars) == {"tmin", "tmax"}
    assert abs(float(ds["tmin"].values[0, 0, 0]) - 9.898) < 0.01
    assert abs(float(ds["tmax"].values[0, 0, 0]) - 25.48) < 0.01
    print("dataset ok:", sorted(ds.data_vars))

    # --- Extract points (guide: 9.4802, 1.7578) --------------------------------------------
    pts = nm.extract_points([(-106.6, 35.1), (-106.3, 34.9)], element="tmin", ids=["ABQ", "EDG"])
    print("points:", [round(float(v), 4) for v in pts.values[0]])
    assert abs(float(pts.values[0, 0]) - 9.4802) < 0.01
    assert abs(float(pts.values[0, 1]) - 1.7578) < 0.01

    # --- Monthly time series (guide: -2.98 ... 18.43 19.49 ... 0.06 -1.84) ------------------
    monthly = pc.fetch(
        os.path.join(root, "nm-monthly"),
        element="tmin",
        start="2024-01",
        end="2024-12",
        geometry=AREA,
        res="4km",
    )
    ts = monthly.extract_points([(-106.6, 35.1)], element="tmin", ids=["ABQ"])
    vals = [round(float(v), 2) for v in ts.values]
    print("monthly tmin:", vals)
    assert vals[0] == -2.98 and vals[7] == 19.49 and vals[11] == -1.84

    # --- Version status: release_info (offline), provisional filter, boundary ---------------
    recent = (date.today() - timedelta(days=7)).isoformat()
    nm.fetch(element="tmin", dates=recent)
    info = nm.release_info()
    print("release_info:", len(info), "records over", sorted({r.element for r in info}))
    assert {r.element for r in info} == {"tmin", "tmax"}
    old_recs = [r for r in info if r.data_date == OLD.replace("-", "")]
    assert old_recs and all(r.provisional is False and r.grid_count == 8 for r in old_recs)
    recent_rec = next(r for r in info if r.data_date == recent.replace("-", ""))
    assert (
        recent_rec.provisional is True and recent_rec.grid_count < 8
    )  # a week old → still climbing
    prov = [r.data_date for r in info if r.provisional]
    assert prov == [recent.replace("-", "")]
    boundary = pc.provisional_boundary("tmin", res="4km")
    print("provisional_boundary:", boundary)
    assert boundary.count("-") == 2

    # --- check_updates: nothing just-fetched is stale --------------------------------------
    assert nm.check_updates(element="tmin") == []
    print("check_updates: []")

    # --- 30-year normals (guide: period 1991-2020, M5, an91/r2207h, normals/9120.b) --------
    norm = pc.fetch_normals(
        os.path.join(root, "nm-normals"),
        element="tmin",
        timestep="monthly",
        period="202001",
        geometry=AREA,
        res="4km",
    )
    jan = norm.to_dataarray("tmin")
    print("normal:", jan.attrs.get("prism_normals_period"), jan.attrs.get("prism_normals_version"))
    assert jan.attrs["prism_normals_period"] == "1991-2020"
    assert jan.attrs["prism_normals_version"] == "M5"
    assert "prism_release_date" not in jan.attrs

    # --- Reopen / remove (dashed date) / destroy -------------------------------------------
    reopened = pc.open(os.path.join(root, "nm"))
    assert reopened.geometry.equals(AREA)
    removed = reopened.remove(dates=[OLD], elements=["tmin"])  # dashed date, as the guide shows
    assert removed == [("tmin", "us", "4km", OLD.replace("-", ""))], removed
    reopened.destroy()
    assert not os.path.exists(os.path.join(root, "nm"))

    print("\nOK - the getting-started guide matches live PRISM.")


if __name__ == "__main__":
    main()
