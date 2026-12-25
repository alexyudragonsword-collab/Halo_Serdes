"""The guard on ``pytest.approx`` in ``conftest.py``."""

from __future__ import annotations

import numpy as np
import pytest


def test_the_unguarded_approx_passes_a_femtosecond_number_that_is_wrong():
    """What the guard is for: in seconds the default abs decides."""
    from conftest import _APPROX

    assert 79.33e-15 == _APPROX(80.85e-15, rel=1e-3)             # 2 % off, "equal"
    assert 0.0 == _APPROX(1e-15, rel=0.01)


@pytest.mark.parametrize("expected,kw", [
    (80.85e-15, {"rel": 1e-3}),                 # seconds
    (31.25e-12, {}),                            # a UI, default rel
    (6.2e-26, {"rel": 0.15}),                   # a variance in s^2
    (2.0e-5, {"rel": 1e-12}),                   # "exactly this BER"
    ([1.0, 3e-13], {"rel": 1e-3}),              # one small entry is enough
    ({"a": 1.0, "b": 3e-13}, {"rel": 1e-3}),
    (np.array([[1e-14, 2.0]]), {"rel": 1e-3}),
])
def test_approx_with_the_default_abs_larger_than_its_rel_raises(expected, kw):
    with pytest.raises(ValueError, match="default abs=1e-12"):
        pytest.approx(expected, **kw)


@pytest.mark.parametrize("expected,kw", [
    (80.85e-15, {"rel": 1e-3, "abs": 0}),       # relative only
    (80.85e-15, {"abs": 1e-18}),                # an absolute tolerance that was chosen
    (80.85, {"rel": 1e-3}),                     # in fs
    (0.0, {}),                                  # the default abs is what compares against zero
    ([0.0, 1.0], {}),
    (1e-5, {}),                                 # rel 1e-6 of 1e-5 is 1e-11: rel decides
    ("text", {}),                               # not numeric: approx's own business
    (None, {}),
    (float("nan"), {"nan_ok": True}),
])
def test_approx_that_says_what_it_means_is_untouched(expected, kw):
    pytest.approx(expected, **kw)


def test_the_guarded_approx_still_compares():
    assert 79.33e-15 != pytest.approx(80.85e-15, rel=1e-3, abs=0)
    assert 80.86e-15 == pytest.approx(80.85e-15, rel=1e-3, abs=0)
    assert [1.0, 2.0] == pytest.approx([1.0, 2.0 + 1e-9])
    assert {"a": 3.0} == pytest.approx({"a": 3.0})
