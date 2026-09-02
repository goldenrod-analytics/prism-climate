"""Dates in, at the boundary.

A PRISM date is a **label**, not an instant. The grid tagged ``20260415``
covers the 24 hours ending 12Z on the 15th, which ``prism_day_definition``
records; in New Mexico that window is roughly 6am on the 14th to 6am on the
15th local time, so PRISM's "15 April" is mostly the local 14th.

That is why a ``datetime.date`` is accepted and a ``datetime.datetime`` is not.
A date is a label, matching what PRISM's filenames are. An instant is not: it
can only become a label by a conversion this library has no basis to make, and
making it silently would undo the point of recording the day definition at all.
"""

from __future__ import annotations

import datetime as dt
from typing import get_args, get_type_hints

import pytest

from prism_climate import _as_date_list, _as_date_token, _resolve_dates


def test_a_date_becomes_its_token() -> None:
    assert _as_date_token(dt.date(2026, 4, 15)) == "20260415"


def test_a_string_passes_through_unchanged() -> None:
    """The wire format stays exactly what it was; this only adds a second way
    in. Monthly and annual tokens are strings only -- a `date` is always a day."""
    for token in ("20260415", "202604", "2026"):
        assert _as_date_token(token) == token


def test_a_datetime_is_refused_with_its_reason() -> None:
    """The message has to say why, or the next person adds `datetime` support
    thinking it was an oversight."""
    with pytest.raises(TypeError, match="label, not an instant"):
        _as_date_token(dt.datetime(2026, 4, 15, 23, 0, tzinfo=dt.UTC))


def test_an_aware_datetime_is_refused_too() -> None:
    """Especially an aware one: `2026-04-15T23:00-07:00` is the 15th or the
    16th depending on a conversion nobody asked for, which is exactly the
    ambiguity refusing this prevents."""
    aware = dt.datetime(2026, 4, 15, 23, 0, tzinfo=dt.timezone(dt.timedelta(hours=-7)))

    with pytest.raises(TypeError, match="datetime"):
        _as_date_token(aware)


def test_a_list_may_mix_dates_and_strings() -> None:
    """Nothing forces a caller to convert a whole list to match."""
    mixed = _as_date_list([dt.date(2026, 4, 15), "20260503"])

    assert mixed == ["20260415", "20260503"]


def test_a_single_date_is_not_treated_as_a_sequence() -> None:
    """`date` is not iterable, but neither is `str`, and the string case needed
    a guard -- so this pins that the same guard covers both."""
    assert _as_date_list(dt.date(2026, 4, 15)) == ["20260415"]


def test_a_range_accepts_dates_at_both_ends() -> None:
    tokens = _resolve_dates(None, dt.date(2026, 4, 15), dt.date(2026, 4, 17))

    assert tokens == ["20260415", "20260416", "20260417"]


def test_a_range_may_mix_a_date_and_a_string() -> None:
    tokens = _resolve_dates(None, "20260415", dt.date(2026, 4, 17))

    assert tokens == ["20260415", "20260416", "20260417"]


def test_a_datetime_range_end_is_refused() -> None:
    """The refusal has to hold on every way in, or the ambiguity just moves."""
    with pytest.raises(TypeError, match="label, not an instant"):
        _resolve_dates(None, dt.date(2026, 4, 15), dt.datetime(2026, 4, 17, 12, 0, tzinfo=dt.UTC))


def test_a_datetime_is_caught_before_the_date_branch() -> None:
    """`datetime` subclasses `date`, so checking for `date` first would accept
    every instant and silently truncate it to a day -- the exact bug the refusal
    exists to prevent. This pins the branch order rather than trusting it.
    """
    instant = dt.datetime(2026, 4, 15, 23, 0, tzinfo=dt.UTC)

    assert isinstance(instant, dt.date), "datetime no longer subclasses date; revisit the guard"
    with pytest.raises(TypeError):
        _as_date_token(instant)


# --- the same promise, on every entry point that takes a date ------------------------------
#
# The module-level `fetch` is only one way in. `Destination.fetch` and `Destination.remove`
# take dates too, and a promise the type checker cannot see is not the promise being asked
# for -- the whole point of accepting a `date` is that a wrong date fails at type-check time
# rather than at runtime.

import prism_climate as pc  # noqa: E402

from .test_init import AREA, FakeFetcher  # noqa: E402


def _admits(annotation: object, wanted: type) -> bool:
    """Does this (possibly nested) annotation accept ``wanted`` anywhere in it?"""
    if annotation is wanted:
        return True
    return any(_admits(arg, wanted) for arg in get_args(annotation))


def _destination(tmp_path, fetcher=None):
    return pc.fetch(
        tmp_path / "nm",
        element="tmin",
        dates="2025-05-01",
        geometry=AREA,
        res="800m",
        _fetcher=fetcher or FakeFetcher(),
    )


@pytest.mark.parametrize("parameter", ["dates", "start", "end"])
def test_destination_fetch_declares_that_it_takes_a_date(parameter: str) -> None:
    """The signature *is* the fix.

    `Destination.fetch` delegates to `_resolve_dates`, so passing a `date` has
    always worked at runtime -- a runtime test alone would have passed before
    this change and proved nothing. What was missing is the declaration, and a
    consumer running mypy is told the argument is `str` and rejected.
    """
    hints = get_type_hints(pc.Destination.fetch)

    assert _admits(hints[parameter], dt.date), f"Destination.fetch({parameter}=) refuses a date"


def test_destination_fetch_takes_a_date(tmp_path) -> None:
    fake = FakeFetcher()
    dest = _destination(tmp_path, fake)

    dest.fetch(element="tmin", dates=dt.date(2025, 5, 8))

    assert "tmin:20250508" in fake.grid_calls


def test_destination_fetch_takes_a_date_range_mixed_with_strings(tmp_path) -> None:
    fake = FakeFetcher()
    dest = _destination(tmp_path, fake)

    dest.fetch(element="tmin", start="20250508", end=dt.date(2025, 5, 10))

    assert "tmin:20250509" in fake.grid_calls
    assert "tmin:20250510" in fake.grid_calls


def test_destination_fetch_refuses_a_datetime(tmp_path) -> None:
    dest = _destination(tmp_path)

    with pytest.raises(TypeError, match="label, not an instant"):
        dest.fetch(element="tmin", dates=dt.datetime(2025, 5, 8, 23, 0, tzinfo=dt.UTC))


def test_destination_remove_takes_a_date(tmp_path) -> None:
    """`remove` normalises with `_digits`, which does `date.replace("-", "")`.
    On a `datetime.date` that resolves to `date.replace()` -- the year/month/day
    one -- so it raises a confusing TypeError about arguments rather than
    anything about dates. The removed key must also match the stored token."""
    dest = _destination(tmp_path)

    removed = dest.remove(dates=[dt.date(2025, 5, 1)])

    assert [key[3] for key in removed] == ["20250501"]


def test_destination_remove_refuses_a_datetime(tmp_path) -> None:
    """The refusal has to hold on every way in, or the ambiguity just relocates."""
    dest = _destination(tmp_path)

    with pytest.raises(TypeError, match="label, not an instant"):
        dest.remove(dates=[dt.datetime(2025, 5, 1, 23, 0, tzinfo=dt.UTC)])
