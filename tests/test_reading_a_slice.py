"""Reading part of a destination, and seeing what one holds (todo item 8).

The last piece of the item. Assembling a cube stopped duplicating the data and a
point series stopped paying for the whole archive, but there was still no way to say
"just these dates" — a five-year destination read for one week decoded five years.

`dates=` / `start=` / `end=` on the three read methods filter the stored keys before
anything is opened, so the cost is the slice. `dates()` answers what a destination
holds, which you need before you can ask for part of it: `release_info()` does carry
the dates, but it is named for release metadata and hands back five fields when you
want one list.

**A date the destination does not hold raises rather than being skipped.** Returning
149 days when 150 were asked for is how a sum goes wrong with nothing in the caller's
code to show it, and the escape hatch is explicit now that `dates()` exists: filter
your own list against it and you get the intersection, having said you wanted one.
Strict is also the reversible choice — loosening later breaks nobody, tightening does.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest
import xarray.testing as xrt
from shapely.geometry import box, mapping

import prism_climate as pc
from prism_climate._errors import DateNotStored, PermanentError, PrismClimateError
from prism_climate._store import Store

from .test_cube_assembly import CELL, NORTH, WEST, _area, _destination, _joined, _write

DATES = ["20240501", "20240502", "20240503", "20240504", "20240505"]
POINT = (WEST + CELL / 2, NORTH - CELL / 2)


def _decode_count(dest, monkeypatch) -> list[str]:
    """Record the date of every grid the read actually opens."""
    opened: list[str] = []
    original = type(dest)._decode_entry

    def spy(self, key):
        opened.append(key[3])
        return original(self, key)

    monkeypatch.setattr(type(dest), "_decode_entry", spy)
    return opened


# --- dates(): what a destination holds --------------------------------------------------------


def test_dates_lists_one_element_in_prisms_own_token_form(tmp_path) -> None:
    """The same form `release_info().data_date` gives, so what comes out of `dates()`
    goes straight back into `dates=` without a conversion step in between."""
    dest = _destination(tmp_path, DATES, side=6)

    assert dest.dates(element="tmin") == DATES
    assert dest.dates(element="tmin") == sorted({r.data_date for r in dest.release_info()})


def test_dates_without_an_element_unions_every_variable(tmp_path) -> None:
    """A destination need not hold the same dates for every variable: a fetch stores each
    variable as its own download, so one can land where the other failed."""
    store = Store.create(
        tmp_path / "dest", region="us", resolution="800m", geometry=mapping(_area(6))
    )
    for index, date in enumerate(DATES[:3]):
        _write(store, date, element="tmin", index=index, side=6)
    for index, date in enumerate(DATES[:2]):
        _write(store, date, element="tmax", index=index, side=6)
    dest = pc.open(tmp_path / "dest")

    assert dest.dates(element="tmin") == DATES[:3]
    assert dest.dates(element="tmax") == DATES[:2]
    assert dest.dates() == DATES[:3]  # the union, each date once


def test_dates_for_an_element_that_is_not_there_is_an_empty_list(tmp_path) -> None:
    """Asking what a destination holds is a question, not a request, so it answers
    "nothing" rather than refusing. `to_dataarray` still raises for the same element —
    that one *is* a request."""
    dest = _destination(tmp_path, DATES, side=6)

    assert dest.dates(element="tmax") == []


# --- the filter -------------------------------------------------------------------------------


def test_a_list_of_dates_returns_exactly_those_dates(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=6)

    cube = dest.to_dataarray("tmin", dates=["20240502", "20240504"])

    assert [str(t)[:10] for t in cube["time"].values] == ["2024-05-02", "2024-05-04"]


def test_a_start_end_range_returns_the_closed_interval(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=6)

    cube = dest.to_dataarray("tmin", start="20240502", end="20240504")

    assert [str(t)[:10] for t in cube["time"].values] == [
        "2024-05-02",
        "2024-05-03",
        "2024-05-04",
    ]


def test_both_a_list_and_a_range_is_refused(tmp_path) -> None:
    """The rule `fetch` already enforces, applied to reads so there is one rule."""
    dest = _destination(tmp_path, DATES, side=6)

    with pytest.raises(ValueError, match="not both"):
        dest.to_dataarray("tmin", dates=["20240502"], start="20240503", end="20240504")


def test_no_date_arguments_reads_the_whole_destination_as_before(tmp_path) -> None:
    """The regression guard that matters most: every existing caller passes no dates."""
    dest = _destination(tmp_path, DATES, side=6)

    xrt.assert_identical(dest.to_dataarray("tmin"), _joined(dest, "tmin"))


def test_the_date_forms_are_the_ones_accepted_everywhere_else(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=6)

    token = dest.to_dataarray("tmin", dates=["20240502"])
    dashed = dest.to_dataarray("tmin", dates=["2024-05-02"])
    as_date = dest.to_dataarray("tmin", dates=[dt.date(2024, 5, 2)])

    xrt.assert_identical(token, dashed)
    xrt.assert_identical(token, as_date)

    # An instant is refused here as it is at fetch: a PRISM date labels a 12Z-bounded
    # window, and resolving an instant to one would pick a day silently.
    with pytest.raises(TypeError, match="not an instant"):
        dest.to_dataarray("tmin", dates=[dt.datetime(2024, 5, 2, 12)])


def test_only_the_requested_dates_are_opened(tmp_path, monkeypatch) -> None:
    """The point of the filter: it runs on the stored keys, before any grid is read."""
    dest = _destination(tmp_path, DATES, side=6)
    opened = _decode_count(dest, monkeypatch)

    dest.to_dataarray("tmin", dates=["20240503"])

    assert opened == ["20240503"]


def test_a_dataset_filters_every_variable_alike(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, elements=("tmin", "tmax"), side=6)

    ds = dest.to_dataset(["tmin", "tmax"], dates=["20240502", "20240503"])

    assert ds.sizes["time"] == 2
    assert set(ds.data_vars) == {"tmin", "tmax"}
    assert "tmin_prism_release_date" in ds.coords  # per-variable scoping survives the filter
    assert "tmax_prism_release_date" in ds.coords


def test_point_extraction_takes_the_filter_and_opens_only_those_dates(
    tmp_path, monkeypatch
) -> None:
    dest = _destination(tmp_path, DATES, side=6)
    opened = _decode_count(dest, monkeypatch)

    series = dest.extract_points([POINT], element="tmin", start="20240502", end="20240503")

    assert series.sizes["time"] == 2
    assert opened == ["20240502", "20240503"]


def test_the_filter_composes_with_geometry_and_mask(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=10)
    smaller = box(WEST + CELL, NORTH - 5 * CELL, WEST + 4 * CELL, NORTH - CELL)

    cube = dest.to_dataarray("tmin", dates=["20240502"], geometry=smaller, mask="outside")

    assert cube.sizes["time"] == 1
    assert cube.sizes["x"] < dest.to_dataarray("tmin").sizes["x"]
    assert np.isnan(cube.values).any() and np.isfinite(cube.values).any()


# --- the refusal ------------------------------------------------------------------------------


def test_a_date_the_destination_does_not_hold_raises_and_says_which(tmp_path) -> None:
    dest = _destination(tmp_path, DATES, side=6)

    with pytest.raises(DateNotStored) as caught:
        dest.to_dataarray("tmin", dates=["20240502", "20240509"])

    message = str(caught.value)
    assert "20240509" in message, "the message must name the date that is missing"
    assert "20240501" in message and "20240505" in message, "and what the destination does hold"


def test_a_long_list_of_missing_dates_is_summarised(tmp_path) -> None:
    """A range off by a year names 365 dates, and a message nobody reads to the end says
    nothing. Name a handful and count the rest."""
    dest = _destination(tmp_path, DATES, side=6)

    with pytest.raises(DateNotStored) as caught:
        dest.to_dataarray("tmin", start="20240601", end="20240630")

    message = str(caught.value)
    assert "20240601" in message
    assert "and 24 more" in message
    assert "20240630" not in message, "the whole list should not be printed"


def test_every_requested_date_missing_raises_the_same_error(tmp_path) -> None:
    """Not a different error for "none of them" than for "one of them" — a caller
    handling the case should not have to handle it twice."""
    dest = _destination(tmp_path, DATES, side=6)

    with pytest.raises(DateNotStored):
        dest.to_dataarray("tmin", dates=["20240601", "20240602"])


def test_a_range_reaching_past_what_was_fetched_raises_too(tmp_path) -> None:
    """One rule for both date forms. A range is as much a request as a list is."""
    dest = _destination(tmp_path, DATES, side=6)

    with pytest.raises(DateNotStored, match="20240506"):
        dest.to_dataarray("tmin", start="20240504", end="20240507")


def test_the_refusal_is_catchable_as_a_permanent_error(tmp_path) -> None:
    """It is a caller's mistake rather than a PRISM problem, and an existing
    `except PrismClimateError` must keep working."""
    assert issubclass(DateNotStored, PermanentError)
    assert issubclass(DateNotStored, PrismClimateError)
    assert DateNotStored is pc.DateNotStored  # exported, so a caller can name it
