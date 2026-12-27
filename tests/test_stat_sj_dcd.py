"""White SJ and DCD in the statistical engine (2026-11-01).

Until then the statistical engine left both out (its approximation list
said so), and read 0.04-0.31x the time engine under 0.04-0.1 UI of SJ above
the loop bandwidth, 0.04-0.51x under DCD. A tone is left on the sampler at
``A |E(f)|`` by the loop the receiver has (``LoopSolution.sj_residual``) and
read as its arcsine on top of the smear; the bang-bang loop's gain and noise
take the swing. DCD moves the transmitter's own two edges by half of it with
their sign, the rest linearised, and an adapting receiver's levels follow the
offset (``stat_noise.dcd_absorbed``)."""

import dataclasses
import warnings

import numpy as np
import pytest

from halo_serdes.cdr.linear import LoopParams, error_response, mm_loop_solution
from halo_serdes.engine import stat_loop
from halo_serdes.engine.statistical import run_statistical
from halo_serdes_app.config_bridge import load_preset


def _with(cfg, side="tx", **clock):
    blk = getattr(cfg, side)
    return dataclasses.replace(cfg, **{side: dataclasses.replace(
        blk, clock=dataclasses.replace(blk.clock, **clock))})


def test_a_tone_is_read_as_its_arcsine():
    d, w, rest = stat_loop.sj_phase_offsets(((0.1, 1e9),), osr=16)
    assert w.sum() == pytest.approx(1.0) and rest == 0.0
    assert np.sum(w * d) == pytest.approx(0.0, abs=1e-12)
    assert np.sqrt(np.sum(w * d * d)) == pytest.approx(0.1 * 16 / np.sqrt(2.0), rel=1e-9)
    assert np.max(np.abs(d)) <= 0.1 * 16
    d2, w2, rest2 = stat_loop.sj_phase_offsets(((0.1, 1e9), (0.05, 3e8), (0.02, 1e7)), osr=16)
    assert d2.size == d.size ** 2 and rest2 == pytest.approx(0.02 / np.sqrt(2.0))
    assert stat_loop.sj_phase_offsets((), osr=16)[0].size == 1


def test_a_linear_loop_leaves_each_tone_at_its_error_response():
    lp = LoopParams(f_update=1e9, kp_ui=0.01, ki_ui=1e-4)
    sol = mm_loop_solution(lp, 1.0, 1e-4, lambda e: 0.0, tones=((0.2, 1e5), (0.2, 4e8)))
    (lo, f_lo), (hi, f_hi) = sol.sj_residual
    assert (f_lo, f_hi) == (1e5, 4e8)
    assert lo == pytest.approx(0.2 * error_response(np.array([1e5]), lp, 1.0)[0])
    assert lo < 0.01 and hi > 0.15                     # tracked below the loop, left above it


def test_both_clocks_go_through_the_same_loop():
    """The loop tracks the difference of the two clocks: a tone on either
    side is left the same."""
    cfg = load_preset("NRZ 16G mixed-signal")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tx = run_statistical(_with(cfg, "tx", sj_ui=0.05, sj_freq=3e8))
        rx = run_statistical(_with(cfg, "rx", sj_ui=0.05, sj_freq=3e8))
    assert tx.extras["sj_residual_ui"][0][0] == pytest.approx(rx.extras["sj_residual_ui"][0][0], rel=1e-6)
    assert tx.ber == pytest.approx(rx.ber, rel=1e-6, abs=0)


def test_a_tone_costs_more_above_the_loop_than_below_it():
    cfg = load_preset("NRZ 16G mixed-signal")
    cfg = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, noise_rms=0.012))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        base = run_statistical(cfg).ber
        slow = run_statistical(_with(cfg, sj_ui=0.1, sj_freq=2e7))
        fast = run_statistical(_with(cfg, sj_ui=0.1, sj_freq=1e9))
        bigger = run_statistical(_with(cfg, sj_ui=0.12, sj_freq=1e9)).ber
    assert slow.extras["sj_residual_ui"][0][0] < 0.02 < 0.09 < fast.extras["sj_residual_ui"][0][0]
    assert base < slow.ber < fast.ber < bigger
    # the swing flattens the detector: the loop's gain falls
    assert fast.extras["clock_loop"].k_pd < slow.extras["clock_loop"].k_pd


def test_a_tone_the_loop_cannot_follow_warns():
    """NRZ 16G at 12 mV: 0.3 UI at 50 MHz has the loop follow it at 0.41 of
    its slew (the kernel slipped, 2 UI RMS); 0.1 UI at 300 MHz at 0.35 (it
    held, its residual tone 0.0947 against the model's 0.0944)."""
    cfg = load_preset("NRZ 16G mixed-signal")
    cfg = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, noise_rms=0.012))
    with pytest.warns(UserWarning, match="SJ tone at 50.0 MHz"):
        run_statistical(_with(cfg, sj_ui=0.3, sj_freq=5e7))
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        run_statistical(_with(cfg, sj_ui=0.1, sj_freq=3e8))
    assert not [r for r in rec if "SJ tone" in str(r.message) or "RMS of phase" in str(r.message)]


def test_dcd_alone_is_modelled_and_absent_changes_nothing():
    from halo_serdes.engine import stat_noise

    cfg = load_preset("PAM4 32G mixed-signal")
    seen = []
    orig = stat_noise.dcd_absorbed

    def grab(*a, **k):
        seen.append(orig(*a, **k))
        return seen[-1]

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        base = run_statistical(cfg).ber
        import halo_serdes.engine.statistical as st
        st.dcd_absorbed = grab
        try:
            with_dcd = run_statistical(_with(cfg, dcd_ui=0.08)).ber
        finally:
            st.dcd_absorbed = orig
    assert with_dcd > base
    jit = seen[len(seen) // 2]
    # the adapting levels move to their mean offset: all four down, by mV (time engine
    # at 6 mV: -4.65 / -3.19 / -3.33 / -5.22 mV; the model -4.75 / -3.72 / -4.08 / -5.84)
    assert jit.level_mean is not None and jit.level_mean.shape == (4,)
    assert np.all(jit.level_mean < 0.0) and np.all(jit.level_mean > -0.012)


@pytest.mark.needs_jit
def test_invariant3_adc_under_sj_and_dcd():
    """The 224G preset at 2.5 mV on independent symbols, the FFE the time
    engine adapted: SJ 0.05 UI at 50 MHz (above its 0.3 MHz loop, left
    whole) read 0.97x the time engine (0.52x with the tone left out), DCD
    0.06 UI 0.87x (0.23x) over two seeds of 200k symbols."""
    from halo_serdes.channel import ChannelModel
    from halo_serdes.engine import run_time_link

    b = load_preset("PAM4 224G ADC (106 GBd)")
    b = dataclasses.replace(b, rx=dataclasses.replace(b.rx, noise_rms=0.0025),
                            sim=dataclasses.replace(b.sim, n_symbols=150_000))
    cm = ChannelModel.from_config(b)
    for c in (_with(b, sj_ui=0.05, sj_freq=5e7), _with(b, dcd_ui=0.06)):
        sym = np.random.default_rng(1001).integers(0, 4, c.sim.n_symbols)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            t = run_time_link(c, channel=cm, symbols=sym)
            st = run_statistical(c, channel=cm, ffe_taps=t.ffe_taps, ffe_pre=c.rx.ffe.n_pre).ber
        assert t.ber.n_errors > 150, t.ber.n_errors
        assert 0.6 < st / t.ber.ber < 1.6, (st, t.ber.ber)


def test_jtol_reads_the_statistical_engine_at_a_deep_threshold():
    """A threshold a simulation reaches only with ~1e8 symbols: 1e-6 on the
    NRZ 16G preset (2.3e-8 without SJ), the tolerance falling from inside
    the loop to above it."""
    from halo_serdes.analysis.jtol import jitter_tolerance

    cfg = load_preset("NRZ 16G mixed-signal")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        jt = jitter_tolerance(cfg, [2e7, 1e9], ber_threshold=1e-6, amp_lo=0.01, amp_hi=1.0,
                              iters=5, engine="statistical")
    assert jt.tol_ui[0] > jt.tol_ui[1] > 0.0
    with pytest.raises(ValueError, match="engine"):
        jitter_tolerance(cfg, [1e9], engine="kernel")


def _nrz16(noise):
    cfg = load_preset("NRZ 16G mixed-signal")
    return dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, noise_rms=noise))


def test_a_tone_period_is_whole_cycles_in_whole_symbols():
    from halo_serdes.engine.stat_pattern_phase import _tone_period

    assert _tone_period(150e6 / 16e9) == (107, 1)          # 0.3 % off
    assert _tone_period(600e6 / 16e9) == (80, 3)           # exact
    assert _tone_period(1e9 / 16e9) == (48, 3)             # 16 symbols a cycle: three of them
    assert _tone_period(20e6 / 16e9) == (800, 1)
    for f_cyc in (0.0031, 0.0094, 0.02, 0.11, 0.37, 0.49):
        p, q = _tone_period(f_cyc)
        assert p >= 2 * q + 1 and abs(q / p - f_cyc) <= 0.02 * f_cyc
    with pytest.raises(ValueError, match="Nyquist"):
        _tone_period(0.5)


@pytest.mark.needs_jit
def test_a_tone_is_driven_through_the_pattern_phase_chain():
    """ROADMAP P2 #45: with the no-tone factor the NRZ 16G read sat 0.39x the
    kernel at 0.1 UI, 150 MHz (16 mV, independent symbols) and 0.21x at
    12 mV -- the phase and the data are correlated more under the swing than
    without it, and the residue's own density is not the hunting's swung.
    The tone drives the chain itself now. Time engine, 8 seeds of 1M
    independent symbols, the seeds without a slip, after the first quarter
    (2026-12-26): 2.478e-4 (739 errors) and 9.275e-5 (484) -- the 400k runs
    first quoted here (2.42e-4, 7.42e-5) ended before the DFE's taps had
    settled. The engine 0.95x / 0.82x with the joint read's own DFE
    (``test_pattern_phase``), 0.73x / 0.56x without."""
    from halo_serdes.engine import statistical as S

    for noise, td, lo_old in ((0.016, 2.478e-4, 0.5), (0.012, 9.275e-5, 0.3)):
        cfg = _with(_nrz16(noise), sj_ui=0.1, sj_freq=150e6)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            new = run_statistical(cfg)
            S._TONE_CHAIN = False
            try:
                old = run_statistical(cfg)
            finally:
                S._TONE_CHAIN = True
        pp = new.extras["pattern_phase"]
        # whole periods of the tone, and the 152 symbols the far history's
        # fields are warmed for on this channel (whole periods until 2026-12-27)
        assert pp.converged and (pp.steps - 152) % 107 == 0
        assert pp.factor > 1.5 > old.extras["pattern_phase"].factor
        assert 0.7 < new.ber / td < 1.15                   # 0.95 / 0.82
        assert old.ber / td < lo_old                       # 0.38 / 0.17


def test_a_followed_tone_and_a_slow_one_keep_their_reads():
    """Below the chain's longest period (1024 symbols: 15.6 MHz at 16 GBd) a
    tone is followed and read as before; at 20-60 MHz the driven read sits
    within 25 % of the kernel's (1.03-1.04x at 16 mV, 1.11-1.17x before the
    read with no tone's terms were brought under the tone, 2026-12-27; 8
    seeds of 1M, the seeds without a slip, after the first quarter: 0.2 UI
    at 20 MHz 4.477e-5, 267 errors)."""
    cfg = _nrz16(0.016)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        slow = run_statistical(_with(cfg, sj_ui=0.2, sj_freq=5e6))
        mid = run_statistical(_with(cfg, sj_ui=0.2, sj_freq=20e6))
    assert slow.extras["pattern_phase"].steps < 400        # the undriven chain
    assert (mid.extras["pattern_phase"].steps - 152) % 800 == 0 and mid.extras["pattern_phase"].converged
    assert mid.ber / 4.477e-5 == pytest.approx(1.03, abs=0.12)


def test_what_a_tone_run_costs_is_held(monkeypatch):
    """ROADMAP P2 #45 (g), 2026-12-27. Bringing the far history and the
    votes' source under the tone made a tone run at low noise 1.5-2.4x
    slower: the GUI's deep-BER JTOL study went from 348 to 546 s on this
    preset (a quiet 4-core machine), and its documents had gone on saying one
    to two minutes. Back to 310 s with the reads where they were (2e-6 of
    themselves). Counted here, since
    a clock is no test: the tone's residual is solved in a dozen describing
    gains over the edge samples (28 on half steps alone, 0.15 s each), and
    the far history's fields are warmed for their own memory (152 symbols
    here), not for whole windows of the tone -- warming them twice as long
    leaves the read where it is."""
    from halo_serdes.cdr import linear
    from halo_serdes.engine import stat_pattern_phase as spp

    calls = []
    orig = linear.BbEdgeStats.describing_gain

    def counted(self, *a, **k):
        calls.append(1)
        return orig(self, *a, **k)

    monkeypatch.setattr(linear.BbEdgeStats, "describing_gain", counted)
    cfg = _with(_nrz16(0.016), sj_ui=0.09, sj_freq=150e6)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        run = run_statistical(cfg)
        n_gain = len(calls)
        monkeypatch.setattr(spp, "_FAR_WARM", 1e-4)
        deeper = run_statistical(cfg)
    assert 0 < n_gain <= 16, n_gain
    steps, more = run.extras["pattern_phase"].steps, deeper.extras["pattern_phase"].steps
    assert (steps - 152) % 107 == 0 and 100 < more - steps < 200, (steps, more)
    assert deeper.ber == pytest.approx(run.ber, rel=1e-5) and deeper.ber != run.ber


def test_a_swing_off_the_chains_grid_carries_no_factor():
    """Half a UI of tone above the loop: the kernel slips (BER 0.49), the
    chain's mass leaves its grid of +-half a UI, and the read is the smear's
    alone -- warned, as before. (The first cut raised here: the shift of the
    read ran past the grid.)"""
    cfg = _with(_nrz16(0.016), sj_ui=0.5, sj_freq=1e9)
    with pytest.warns(UserWarning, match="SJ tone"):
        res = run_statistical(cfg)
    pp = res.extras["pattern_phase"]
    assert pp is not None and not pp.converged and pp.factor == 1.0
    assert res.ber > 1e-2


def test_the_slew_line_is_where_the_warning_starts():
    """``tone_slew_limit_ui`` is the amplitude at which ``tone_slew_fraction``
    reaches ``TONE_SLIP_FRACTION``, at a fixed gain: the line the deep-BER
    JTOL study draws."""
    lp = LoopParams(f_update=1e9, kp_ui=0.01, ki_ui=1e-4)
    freqs = np.array([1e6, 3e7, 4e8])
    lim = stat_loop.tone_slew_limit_ui(lp, 1.0, freqs)
    for a, f in zip(lim, freqs):
        assert stat_loop.tone_slew_fraction(lp, 1.0, ((a, f),)) == pytest.approx(
            stat_loop.TONE_SLIP_FRACTION, rel=1e-9)
    assert lim[0] > lim[1] > lim[2]                    # the loop follows slow tones whole


def test_a_tone_the_loop_cannot_follow_at_all_still_reads():
    """4 UI of SJ on the PAM4 32G preset: the bang-bang model is left with no
    gain and no hunting, the smear is zero, and the density's grid had zero
    span -- a division by zero, on the first run of the GUI's deep-BER JTOL
    (its search starts at its 4 UI ceiling), found 2026-12-27. The read is
    the tone's arcsine alone: a closed eye, with the warning."""
    cfg = _with(load_preset("PAM4 32G mixed-signal"), sj_ui=4.0, sj_freq=1e6)
    with pytest.warns(UserWarning, match="bang-bang detector sees"):
        res = run_statistical(cfg)
    assert 0.05 < res.ber < 0.5, res.ber
    from halo_serdes.analysis import jitter_tolerance_levels
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tol = jitter_tolerance_levels(cfg, [4e8], (1e-6,), amp_lo=0.01, amp_hi=4.0, rtol=0.3)
    assert 0.0 <= tol[0].tol_ui[0] < 4.0, tol[0].tol_ui
