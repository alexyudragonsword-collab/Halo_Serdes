"""Tx jitter injection tests: injected statistics must be recoverable."""

import numpy as np
import pytest

from halo_serdes.config import LinkConfig
from halo_serdes.config.schema import ClockConfig, TxConfig
from halo_serdes.tx.jitter import edge_jitter_seq, jittered_zoh


def _crossings(y: np.ndarray, dt: float, thresh: float = 0.0) -> np.ndarray:
    s = np.signbit(y - thresh)
    idx = np.nonzero(s[:-1] != s[1:])[0]
    frac = (thresh - y[idx]) / (y[idx + 1] - y[idx])
    return (idx + frac) * dt


def test_rj_sigma_recovered():
    ui = 1 / 32e9
    osr = 64  # fine grid for accurate crossing timing
    cfg = LinkConfig(modulation="nrz", symbol_rate=32e9, osr=osr,
                     tx=TxConfig(clock=ClockConfig(rj_ui=0.02)))
    rng = np.random.default_rng(9)
    n_sym = 20_000
    sym = rng.integers(0, 2, size=n_sym)
    v = np.where(sym > 0, 0.5, -0.5)
    jit = edge_jitter_seq(n_sym, cfg, rng, v)
    y = jittered_zoh(v, osr, jit, ui)
    x = _crossings(y, ui / osr)
    # TIE = crossing time minus nearest ideal boundary
    tie = x / ui - np.round(x / ui)
    sigma = np.std(tie)
    assert 0.85 * 0.02 < sigma < 1.15 * 0.02, sigma


def test_dcd_shifts_rise_fall_apart():
    ui = 1 / 32e9
    osr = 64
    dcd = 0.1
    cfg = LinkConfig(modulation="nrz", symbol_rate=32e9, osr=osr,
                     tx=TxConfig(clock=ClockConfig(dcd_ui=dcd)))
    rng = np.random.default_rng(10)
    n_sym = 5_000
    sym = rng.integers(0, 2, size=n_sym)
    v = np.where(sym > 0, 0.5, -0.5)
    jit = edge_jitter_seq(n_sym, cfg, rng, v)
    y = jittered_zoh(v, osr, jit, ui)
    x = _crossings(y, ui / osr)
    tie = x / ui - np.round(x / ui)
    slope_up = y[np.minimum((x / (ui / osr)).astype(int) + 1, y.size - 1)] > 0
    mean_rise = tie[slope_up].mean()
    mean_fall = tie[~slope_up].mean()
    assert abs((mean_rise - mean_fall) - dcd) < 0.02


def test_zero_jitter_is_ideal_zoh():
    ui = 1 / 32e9
    osr = 16
    v = np.array([0.5, -0.5, -0.5, 0.5, 0.5])
    y = jittered_zoh(v, osr, np.zeros(v.size + 1), ui)
    assert np.array_equal(y, np.repeat(v, osr))


# --- jitter-budget helpers (task ①: wire calc_jitter into the pipeline) ---

def test_pattern_period():
    from halo_serdes.analysis import pattern_period

    assert pattern_period("prbs7", "nrz") == 127
    assert pattern_period("prbs31", "nrz") == 2 ** 31 - 1
    assert pattern_period("prbs13q", "pam4") == 2 ** 13 - 1
    assert pattern_period("prbs13", "pam6") == 2 * (2 ** 13 - 1)
    assert pattern_period("prbs13", "pam8") == 2 ** 13 - 1
    assert pattern_period("prqs10", "pam4") == 1023


def test_total_jitter_monotone_in_ber():
    from halo_serdes.analysis import JitterResult, total_jitter

    jr = JitterResult(tie=np.zeros(0), isi=1e-12, dcd=0.5e-12, pj=0.3e-12,
                      rj=0.2e-12, mu_l=-0.2e-12, mu_r=0.2e-12, rj_dd=0.2e-12)
    # deeper BER -> wider total jitter (more Gaussian tail)
    assert total_jitter(jr, 1e-6) < total_jitter(jr, 1e-12) < total_jitter(jr, 1e-15)
    # bounded deterministic floor
    assert total_jitter(jr, 1e-12) > jr.isi + jr.dcd + jr.pj


def test_stage_budget_recovers_injected_rj():
    """A repeating pattern with known Tx RJ: the 'tx' stage Rj must land near
    the injected sigma, and the channel stage must show more ISI than Tx."""
    from halo_serdes.channel import ChannelModel
    from halo_serdes.config.schema import (
        ChannelConfig, CtleConfig, DfeConfig, RxConfig, SimConfig,
    )
    from halo_serdes.engine import run_time_link

    rj = 0.010
    cfg = LinkConfig(
        modulation="nrz", symbol_rate=16e9, osr=32,
        channel=ChannelConfig(kind="analytic", length_m=0.25),
        tx=TxConfig(swing=1.0, clock=ClockConfig(rj_ui=rj)),
        rx=RxConfig(arch="mixed_signal", ctle=CtleConfig(enable=True, peak_db=6.0),
                    dfe=DfeConfig(n_taps=3), noise_rms=0.0),
        sim=SimConfig(n_symbols=127 * 12, seed=2, pattern="prbs7"))
    res = run_time_link(cfg, channel=ChannelModel.from_config(cfg),
                        collect_jitter=True)
    jb = res.extras["jitter_budget"]
    assert set(jb) >= {"tx", "chnl", "ctle"}
    # Tx-stage random jitter recovers the injected sigma within tolerance
    tx_rj_ui = jb["tx"].rj * cfg.symbol_rate
    assert 0.6 * rj < tx_rj_ui < 1.5 * rj, tx_rj_ui
    # channel adds ISI over the (near-clean) Tx output
    assert jb["chnl"].isi > jb["tx"].isi

    # formatting produces a table with one row per stage
    from halo_serdes.analysis import format_jitter_budget

    txt = format_jitter_budget(jb, cfg.ui)
    assert "tx" in txt and "chnl" in txt and "ctle" in txt


def test_budget_none_when_pattern_too_short():
    """Fewer than 4 pattern periods -> a note, not a bogus decomposition."""
    from halo_serdes.config.schema import ChannelConfig, RxConfig, SimConfig
    from halo_serdes.engine import run_time_link

    cfg = LinkConfig(
        modulation="nrz", symbol_rate=16e9, osr=16,
        channel=ChannelConfig(kind="analytic", length_m=0.2),
        tx=TxConfig(swing=1.0, clock=ClockConfig(rj_ui=0.01)),
        rx=RxConfig(arch="mixed_signal", noise_rms=0.0),
        sim=SimConfig(n_symbols=200, seed=1, pattern="prbs7"))
    res = run_time_link(cfg, collect_jitter=True)
    jb = res.extras["jitter_budget"]
    assert jb is not None and "_note" in jb


# ---- dual-Dirac tail fit (rewritten 2026-12-30: Q-scale lines, not a
# free-amplitude Gaussian on a handful of histogram bins) ----

def _dd(x):
    from halo_serdes.analysis.jitter import _dual_dirac
    return _dual_dirac(np.asarray(x, dtype=float))


def test_dual_dirac_on_a_plain_gaussian():
    """Sigma a little under the Gaussian's, the two means a little apart, and
    the extrapolated width at 1e-12 the Gaussian's own."""
    rng = np.random.default_rng(3)
    mu_l, mu_r, sig = _dd(rng.normal(0.0, 1.0, 50_000))
    assert 0.85 < sig < 1.0
    assert -0.6 < mu_l < -0.2 and 0.2 < mu_r < 0.6
    tj = (mu_r - mu_l) + 2 * 6.94 * sig          # Qinv(2e-12) = 6.94
    assert abs(tj / (2 * 7.034) - 1.0) < 0.05    # Qinv(1e-12) = 7.034


def test_dual_dirac_recovers_two_diracs_and_their_sigma():
    rng = np.random.default_rng(4)
    n, d = 50_000, 6.0
    mu_l, mu_r, sig = _dd(rng.normal(0.0, 1.0, n) + rng.choice([-d / 2, d / 2], n))
    assert abs(sig - 1.0) < 0.1
    assert abs((mu_r - mu_l) / d - 1.0) < 0.1


def test_dual_dirac_sigma_under_a_sinusoid():
    """Random jitter under a sinusoid of 1.5 sigma amplitude: the sigma is the
    random one (the old fit read 0.7x on example 22's transmitter stage)."""
    rng = np.random.default_rng(5)
    n = 50_000
    x = rng.normal(0.0, 1.0, n) + 1.5 * np.sin(rng.uniform(0, 2 * np.pi, n))
    mu_l, mu_r, sig = _dd(x)
    assert abs(sig - 1.0) < 0.15
    assert mu_l < 0 < mu_r


def test_dual_dirac_is_quiet_where_there_is_no_random_jitter():
    """A stage with no random jitter (every edge on its mean, a few strays):
    zero sigma and no solver warning -- the old fit sent scipy's "overflow
    encountered in matmul" and "Covariance of the parameters could not be
    estimated" to the user on every run of the PAM4 224G preset."""
    import warnings

    x = np.zeros(50_000)
    x[:7], x[7:12] = 3e-12, -2e-12
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = _dd(x)
        assert out == (0.0, 0.0, 0.0)
        assert _dd(np.zeros(5000)) == (0.0, 0.0, 0.0)


def test_dual_dirac_with_too_few_edges_returns_the_spread():
    rng = np.random.default_rng(6)
    x = rng.normal(0.0, 2e-12, 120)
    s = float(np.std(x))
    assert _dd(x) == (-s, s, s)
    assert _dd([]) == (0.0, 0.0, 0.0)


def test_bathtub_closes_with_deterministic_jitter():
    """More distance between the two Diracs narrows the eye (until
    2026-12-30 the means were swapped and it widened)."""
    from halo_serdes.analysis import JitterResult
    from halo_serdes.analysis.jitter import make_bathtub

    ui = 1e-10
    def tub(dj):
        jr = JitterResult(tie=np.zeros(4), isi=0.0, dcd=0.0, pj=0.0, rj=1e-12,
                          mu_l=-dj / 2, mu_r=dj / 2, rj_dd=1e-12)
        return make_bathtub(jr, ui, n_pts=201)
    t, narrow = tub(20e-12)
    _, wide = tub(0.0)
    assert np.all(narrow >= wide)
    k = 30                                        # 15 ps from the left edge
    # 5 ps past the right Dirac at +10 ps: 0.5 Q(5); with no Dj, 0.5 Q(15)
    assert narrow[k] / (0.5 * 2.87e-7) == pytest.approx(1.0, rel=0.02)
    assert wide[k] < 1e-29                        # the floor of the clip
    # symmetric about the centre of the eye
    assert np.allclose(narrow[::-1], narrow, rtol=1e-9, atol=0.0)
