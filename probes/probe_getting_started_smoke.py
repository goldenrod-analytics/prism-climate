"""Live smoke test of the getting-started operations against real PRISM.

This is a probe by *location* (it hits the live service, so it lives here — never in CI, never
shipped), but a different kind from the others: the rest answer "what does PRISM do?"; this one
answers "does our finished library work end to end against live PRISM?" It walks the operations in
`docs/getting-started.md` and asserts the results are shaped and provenanced as the data contract
promises. There is no `findings.md` entry to write — a clean run is the whole result.

**Polite by design.** It fetches only a handful of small **4km** grids (~25x smaller than 800m) over
a tiny area, and the library paces (2s) and identifies itself by default. Do not scale it up: a rude
load risks an IP block that cuts off PRISM for everyone behind this address (see this directory's
README and `docs/requirements.md` §6). Run it by hand, occasionally, to confirm the live path still
works — for example after a PRISM format change or a transport edit.

Run:  uv run python probes/probe_getting_started_smoke.py
"""

from __future__ import annotations

import os
import tempfile

from shapely.geometry import box

import prism_climate as pc

AREA = box(-106.7, 35.0, -106.5, 35.2)  # a tiny box near Albuquerque, NM
STABLE_DATE = "2024-06-15"  # a safely-stable past daily date (grid count maxed)


def main() -> None:
    dest = os.path.join(tempfile.mkdtemp(prefix="prism_smoke_"), "ts")

    # --- version awareness (metadata only; exercises the live releaseDate range-cap) -------
    cutoff = pc.provisional_boundary("tmax", res="4km")
    print("provisional_boundary(tmax):", cutoff)
    assert cutoff and cutoff.count("-") == 2

    # --- fetch + decode one grid -----------------------------------------------------------
    grids = pc.fetch(dest, element="tmax", dates=STABLE_DATE, geometry=AREA, res="4km")
    da = grids.to_dataarray("tmax")
    print("tmax grid:", da.dims, tuple(da.shape), "units", da.attrs.get("units"))
    assert da.dims == ("time", "y", "x")
    assert da.attrs["units"] == "degC"
    assert da.attrs["prism_day_definition"] == "24h ending 1200Z on the labeled date"
    for attr in ("prism_release_date", "prism_grid_count", "prism_dataset_type", "content_sha256"):
        assert da.attrs.get(attr), f"missing provenance: {attr}"

    # --- masking on read (runs on the loaded grid; no extra download) ----------------------
    masked = grids.to_dataarray("tmax", mask="outside")
    assert masked.sizes == da.sizes  # a mask fills NaN, never shrinks the grid

    # --- several variables -> Dataset ------------------------------------------------------
    grids.fetch(element="tmin", dates=STABLE_DATE)
    ds = grids.to_dataset(["tmin", "tmax"])
    print("dataset vars:", sorted(ds.data_vars))
    assert set(ds.data_vars) == {"tmin", "tmax"}

    # --- point extraction: one point -> (time,) --------------------------------------------
    pt = grids.extract_points([(-106.6, 35.1)], element="tmax", ids=["ABQ"])
    print("point series:", pt.dims, "value", round(float(pt.values[0]), 3))
    assert pt.dims == ("time",)

    # --- version + staleness of stored grids -----------------------------------------------
    info = grids.release_info(element="tmax", start=STABLE_DATE, end=STABLE_DATE)
    print("release_info:", info[0])
    assert info[0].grid_count >= 1
    print("stale:", grids.stale_grids(element="tmax"))
    print("provisional:", grids.provisional_grids(element="tmax"))

    # --- normals: a separate destination, its own provenance -------------------------------
    ndest = os.path.join(tempfile.mkdtemp(prefix="prism_smoke_"), "norm")
    norm = pc.fetch_normals(
        ndest, element="tmin", timestep="monthly", period="202001", geometry=AREA, res="4km"
    )
    nda = norm.to_dataarray("tmin")
    print(
        "normal:",
        nda.dims,
        "period",
        nda.attrs.get("prism_normals_period"),
        "version",
        nda.attrs.get("prism_normals_version"),
    )
    assert nda.attrs["prism_normals_period"] == "1991-2020"
    assert nda.attrs.get("prism_normals_version")
    assert "prism_release_date" not in nda.attrs  # normals have no version service
    assert "prism_grid_count" not in nda.attrs

    print("\nOK - every getting-started operation returned correct live data.")


if __name__ == "__main__":
    main()
