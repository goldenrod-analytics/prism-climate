"""Format check for PRISM's day boundary (docs/requirements.md §2 "Day boundary", §9).

The probe established that a PRISM grid dated D is the 24 hours ending 1200Z on D
(probes/findings.md §1). The library does NOT compute that boundary — PRISM delivers grids that are
already daily — it only records it. So this is a small format/provenance check on the decode path,
not a check of any windowing logic:

  1. A decoded grid stamps the day definition ``"24h ending 1200Z on the labeled date"``
     under both names it is published as: ``prism_day_definition`` and the neutral
     ``day_definition``, which a consumer reading temperatures from more than one source
     can read without a PRISM-shaped name in its own contract.
  2. It preserves PRISM's own date label — the ``time`` coordinate equals the requested date, with
     no silent shift to "correct" the one-day offset.
  3. A grid decoded without a day-definition raises, rather than shipping without it.

Run against a SYNTHETIC fixture grid package (tests/fixtures.py) — never live PRISM data.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pytest

from prism_climate import _normalize
from prism_climate._errors import PrismClimateError
from prism_climate._normalize import to_dataarray
from prism_climate._package import parse_package
from prism_climate.testing import build_grid_zip

# The established convention (probes/findings.md §1); the single source the assertions compare to.
DAY_DEFINITION = "24h ending 1200Z on the labeled date"
FETCH_DT = datetime(2026, 5, 2, tzinfo=UTC)


def _decode(date: str):
    zipped = build_grid_zip(element="tmax", date=date)
    pkg = parse_package(zipped.content, filename=zipped.filename)
    return to_dataarray(pkg, fetch_datetime=FETCH_DT, content_sha256="a" * 64, grid_count=8)


def test_output_stamps_day_definition() -> None:
    da = _decode("20250501")
    assert da.attrs["prism_day_definition"] == DAY_DEFINITION


def test_output_stamps_the_neutral_name_alongside_the_prefixed_one() -> None:
    """Both names, same value, on the same array.

    The prefixed name is the older one and nothing is asked to stop reading it. The neutral
    one exists so a consumer that takes temperatures from more than one source can read the
    day definition without writing a PRISM-shaped attribute name into its own contract.
    """
    da = _decode("20250501")

    assert da.attrs["day_definition"] == DAY_DEFINITION
    assert da.attrs["day_definition"] == da.attrs["prism_day_definition"]


def test_output_preserves_prism_date_label() -> None:
    # the time coordinate equals the requested date; the library never shifts the label.
    da = _decode("20250501")
    assert da["time"].values[0] == np.datetime64("2025-05-01")


def test_missing_day_definition_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    # if the constant were ever blanked, the decoder must refuse to ship the grid, not stay silent.
    monkeypatch.setattr(_normalize, "DAY_DEFINITION", "")
    with pytest.raises(PrismClimateError):
        _decode("20250501")
