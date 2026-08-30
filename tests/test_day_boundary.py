"""Format check for PRISM's day boundary (docs/requirements.md §2 "Day boundary", §9).

The probe established that a PRISM grid dated D is the 24 hours ending 1200Z on D
(probes/findings.md §1). The library does NOT compute that boundary — PRISM delivers grids that
are already daily — it only records it. So this is a small format/provenance check on the decode
path, not a check of any windowing logic:

  1. A decoded grid stamps `prism_day_definition == "24h ending 1200Z on the labeled date"`.
  2. It preserves PRISM's own date label — the `time` coordinate equals the requested date, with
     no silent shift to "correct" the one-day offset.
  3. A missing or altered day-definition raises, rather than shipping a grid without it.

SKIPPED FOR NOW. The decode layer (`_package` / `_normalize`) does not exist yet, and the output
shape `(time, y, x)` is still pending sign-off (docs/requirements.md §3, and the open-decisions
list §9). The build sequence puts this test after those modules (§11). When they land, replace the
skips with real assertions against a SYNTHETIC fixture grid package — a tiny `.tif` + `.info.txt`,
zipped, built by hand — never live PRISM data (the fixtures rule, §10).
"""

import pytest

# The established convention (probes/findings.md §1). Kept here as the single source the real
# assertions will compare against.
DAY_DEFINITION = "24h ending 1200Z on the labeled date"

_PENDING = "pending the decode layer (_package/_normalize) and the output-shape decision — §11"


def test_output_stamps_day_definition() -> None:
    """A decoded grid carries `prism_day_definition` set to the established 12Z string."""
    pytest.skip(_PENDING)


def test_output_preserves_prism_date_label() -> None:
    """The `time` coordinate equals the requested date; the library never shifts the label."""
    pytest.skip(_PENDING)


def test_missing_day_definition_raises() -> None:
    """A grid decoded without a day-definition raises, rather than shipping it silently."""
    pytest.skip(_PENDING)
