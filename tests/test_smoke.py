"""Smoke test: the package imports and exposes a version string.

This is a placeholder so CI has something to run against the skeleton. Real tests follow
the test-list gate in CLAUDE.md, built against synthetic fixture grid packages.
"""

import prism_climate


def test_package_imports() -> None:
    assert isinstance(prism_climate.__version__, str)
    assert prism_climate.__version__
