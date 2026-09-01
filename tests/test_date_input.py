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
