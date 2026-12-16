"""Smoke test so the suite is never empty."""

import unf_scrapers


def test_package_has_version() -> None:
    """The package imports and exposes a version string."""
    assert unf_scrapers.__version__
