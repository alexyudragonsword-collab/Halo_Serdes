"""Shared pytest hooks.

``needs_jit``: an engine-level run (hundreds of thousands of symbols, often
two engines compared) that takes a minute or more on the pure-Python
fallback kernels. Under ``HALO_NO_JIT=1`` -- the CI leg that exercises those
kernels -- it is skipped: the kernels' parity with numba is checked bit for
bit by the kernel tests (``test_cdr_kernel``, ``test_chunked_kernels``,
``test_adc_rx``, ``test_rtl_lockstep``, ``test_fixed_loop``), so a cross-check
between the statistical and the time engine learns nothing new from the
slow path. Measured 2026-10-22 on Python 3.11: the whole suite 2644 s without
numba, the tests now marked 1245 s of it; the 3.10 nojit leg had reached
42 of its 45 CI minutes three PRs in a row. A test file that already defines
its own ``needs_jit = pytest.mark.skipif(<kernel is the Python one>, ...)``
keeps it; both skip the same way.
"""
import os

import pytest

NO_JIT = os.environ.get("HALO_NO_JIT") == "1"


def pytest_collection_modifyitems(config, items):
    if not NO_JIT:
        return
    skip = pytest.mark.skip(reason="needs_jit: minutes on the pure-Python kernels, "
                                   "whose parity the kernel tests cover (HALO_NO_JIT=1)")
    for item in items:
        if "needs_jit" in item.keywords:
            item.add_marker(skip)


# --- approx() on small numbers -------------------------------------------
# ``pytest.approx(x, rel=...)`` also applies its default ``abs=1e-12`` and
# passes whichever tolerance is larger. For seconds, joules, variances or a
# small BER that default is the larger one by orders of magnitude and the
# assertion checks nothing: a test "pinning" a clock's jitter at 80.85 fs
# kept passing when the profile was replaced by one reading 79.33 fs, and a
# probe found 62 such calls in 19 files (2026-12-25, issue #151). The wrapper
# below makes that mistake fail where it is written: an ``approx`` whose
# ``abs`` is left to the default while that default exceeds the relative
# tolerance raises. Say what is meant instead -- ``rel=..., abs=0`` (``abs=0``
# alone compares exactly), other units (fs, mV), or an explicit ``abs=``.
_APPROX = pytest.approx
_DEFAULT_ABS, _DEFAULT_REL = 1e-12, 1e-6


def _smallest_magnitude(expected):
    """The smallest non-zero finite |value| in ``expected``, or None (not
    numeric, empty, all zero: nothing for the default abs to swallow)."""
    import numpy as np

    try:
        vals = list(expected.values()) if isinstance(expected, dict) else expected
        mag = np.abs(np.asarray(vals, dtype=float)).ravel()
    except (TypeError, ValueError):
        return None
    mag = mag[np.isfinite(mag) & (mag > 0)]
    return float(mag.min()) if mag.size else None


def _guarded_approx(expected, rel=None, abs=None, nan_ok=False):
    if abs is None:
        mag = _smallest_magnitude(expected)
        r = _DEFAULT_REL if rel is None else float(rel)
        if mag is not None and mag * r < _DEFAULT_ABS:
            raise ValueError(
                f"pytest.approx(~{mag:.3g}, rel={r:g}): approx's default abs=1e-12 is "
                f"{_DEFAULT_ABS / (mag * r):.3g}x this relative tolerance and would decide the "
                "comparison; pass rel=..., abs=0, compare in other units, or give abs= "
                "explicitly (tests/conftest.py)")
    return _APPROX(expected, rel=rel, abs=abs, nan_ok=nan_ok)


pytest.approx = _guarded_approx
