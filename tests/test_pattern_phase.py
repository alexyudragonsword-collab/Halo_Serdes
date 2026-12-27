"""The pattern-phase factor: a free-running bang-bang loop errs on the data
that drove it late, which a phase-independent bathtub does not hold
(ROADMAP P3 #13; cairn/DSP发端与PR.md §33)."""
import dataclasses

import numpy as np
import pytest

from halo_serdes.channel import ChannelModel
from halo_serdes.engine import run_time_link
from halo_serdes.engine import stat_pattern_phase as spp
from halo_serdes.engine import statistical as st
from halo_serdes_app import config_bridge as cb


def _preset(noise, rj, name="NRZ 16G mixed-signal", **sim):
    cfg = cb.load_preset(name)
    cfg = dataclasses.replace(
        cfg, rx=dataclasses.replace(cfg.rx, noise_rms=noise),
        tx=dataclasses.replace(cfg.tx, clock=dataclasses.replace(cfg.tx.clock, rj_ui=rj)))
    return dataclasses.replace(cfg, sim=dataclasses.replace(cfg.sim, **sim)) if sim else cfg


def _run_lengths(history):
    """Per history: the run of the sampled level ending at it and the run of
    the other level before that, within the window."""
    n_hist = history.shape[1]
    out = np.zeros((history.shape[0], 2), dtype=int)
    for k, row in enumerate(history):
        lb = 0
        while lb < n_hist and row[lb] > 0:
            lb += 1
        la = 0
        while lb + la < n_hist and row[lb + la] < 0:
            la += 1
        out[k] = lb, la
    return out


def test_the_factor_is_what_the_kernel_measured_and_fades_with_noise():
    """NRZ 16G at 12 / 15 / 18 mV + 0.03 / 0.04 / 0.06 UI, on independent
    random data (ROADMAP P3 #15): the free-running kernel errs 1.47 / 1.24 /
    1.00x this engine before the factor (20 / 5 / 3 seeds of 1.6M symbols,
    171 / 348 / 1824 errors); the chain with the loop's integral path gives
    1.35 / 1.18 / 1.05x (the engine then 0.92 / 0.95 / 1.05x the kernel).
    On PRBS31 the kernel errs 1.54 / 1.16 / 1.03x more than on random data.

    2026-10-31, the bang-bang gain and detector noise read off the edge
    samples (ROADMAP P2 #38): the read before the factor fell, so the
    kernel's ratio to it is 1.74 / 1.36 / 1.04x; the factor 1.58 / 1.28 /
    1.09, the engine with it 0.91 / 0.94 / 1.05x the kernel as before.

    2026-11-02, the detector's transitions read on the raw data samples'
    signs, which move with the phase (ROADMAP P2 #44): the read before the
    factor rose, the factor 1.21 / 1.06 / 0.97, the engine with it 0.91 /
    1.00 / 1.05x the kernel.

    2026-12-26, the joint read through the receiver's own DFE with no tone
    too (ROADMAP P2 #45): the factor 1.09 / 0.99 / 0.93, the engine 0.94 /
    0.97 / 1.02x the time engine re-run at length (32 / 8 / 4 seeds of 1.6M,
    256 / 515 / 2054 errors after the first 400k; 1.05 / 1.04 / 1.06x as it
    was). 2026-12-27, the votes' source into the far history: the factor
    1.11 / 1.00 / 0.93, the engine 0.95 / 0.97 / 1.02x."""
    f = []
    for noise, rj in ((0.012, 0.03), (0.015, 0.04), (0.018, 0.06)):
        cfg = _preset(noise, rj)
        s = st.run_statistical(cfg, channel=ChannelModel.from_config(cfg))
        f.append(s.extras["pattern_phase"].factor)
    assert 1.0 < f[0] < 1.2 and 0.93 < f[1] < 1.05 and 0.87 < f[2] < 1.0, f
    assert f[0] > f[1] > f[2], f


def test_deep_the_factor_follows_the_long_run_classes_tails():
    """ROADMAP P3 #14-#16: at 8 mV + 0.019 UI on independent random data
    the kernel (80 seeds of 1.6M symbols, 32 errors) read 1.29x the engine
    before the factor; the chain with the integral path (second-order
    fluxes) gives 1.13, the engine 0.88x the kernel. Its class with the
    errors (a run of 2-3 after 6 or more of the other level, a transition
    next): P(phase > 8.5 samples) 4.2e-5 against the kernel's 6.4e-5.
    2026-10-31 (ROADMAP P2 #38): the read before the factor fell, the kernel
    1.66x it; the factor 1.59, the engine with it 0.97x the kernel (0.96x
    with the Gaussian gain). 2026-11-02 (ROADMAP P2 #44, the data samples'
    signs): the factor 1.15, the engine with it 0.96x the kernel.
    2026-12-26 (ROADMAP P2 #45): the kernel re-run at length, 200 seeds of
    1.6M, 73 errors after the first quarter: 3.05e-7 -- and the engine 1.29x
    it, not 0.96x: the read before the factor has risen 1.6x since (1.12x
    the kernel by itself) and nothing asserted the ratio. It is asserted
    now, as found. Read through the DFE where it settles
    (``_JOINT_DFE_WITHOUT_A_TONE``) the factor is 1.46 and the engine 1.64x:
    why that read was first held to a tone. Later that day, with what the
    time engine was measured to do besides (the next symbol's rest after an
    error, the far history's mean, the held taps where the engine has them:
    ``test_the_far_history_leans_where_the_loop_is_late``): the factor
    1.05, the engine 1.17x. 2026-12-27, the votes' source into the far
    history: the factor 1.08, the engine 1.21x."""
    cfg = _preset(0.008, 0.019)
    cm = ChannelModel.from_config(cfg)
    res = st.run_statistical(cfg, channel=cm)
    pp = res.extras["pattern_phase"]
    assert 0.95 < pp.factor < 1.15, pp.factor
    assert 1.0 < res.ber / 3.05e-7 < 1.35, res.ber / 3.05e-7
    assert pp.dfe_taps is not None
    with pytest.MonkeyPatch.context() as mp:    # the read as it was (PR #154)
        mp.setattr(spp, "_JOINT_DFE_WITHOUT_A_TONE", False)
        mp.setattr(spp, "_HELD_TAPS_AS_THE_ENGINE", False)
        was = st.run_statistical(cfg, channel=cm)
    assert 1.2 < was.ber / 3.05e-7 < 1.4, was.ber / 3.05e-7
    with pytest.MonkeyPatch.context() as mp:    # the taps and the runs of errors alone
        mp.setattr(spp, "_FOLLOW_REST", False)
        mp.setattr(spp, "_FAR_HISTORY", False)
        mp.setattr(spp, "_HELD_TAPS_AS_THE_ENGINE", False)
        own = st.run_statistical(cfg, channel=cm)
    assert 1.5 < own.ber / 3.05e-7 < 1.8, own.ber / 3.05e-7
    assert pp.converged and pp.steps < 600
    lbla = _run_lengths(pp.history)
    worst = ~pp.next_same & np.isin(lbla[:, 0], (1, 2)) & (lbla[:, 1] >= 6)
    du = float(pp.phase_grid[1] - pp.phase_grid[0])
    late = pp.phase_grid > 8.5
    tail = float(pp.cond_density[worst][:, late].sum(axis=1).mean() * du)
    everyone = float(pp.cond_density[:, late].sum(axis=1).mean() * du)
    assert 2e-5 < tail < 1.2e-4 and tail > 5 * everyone, (tail, everyone)


def test_below_one_where_the_stationary_density_runs_heavy():
    """NRZ 28G analytic at 10 mV: the kernel's phase (10 seeds of 1.6M
    symbols, independent data) has P(> 2 samples) 2e-5, the engine's
    stationary density 1.6e-4, the chain 1e-6 -- the factor carries that
    marginal, and reads 0.13 (until 2026-10-26 floored at 1)."""
    cfg = cb.load_preset("NRZ 28G analytic (COM/xtalk)")
    cfg = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, noise_rms=0.010))
    pp = st.run_statistical(cfg, channel=ChannelModel.from_config(cfg)).extras["pattern_phase"]
    assert pp.factor < 0.3 and pp.converged, pp.factor
    assert pp.factor == pp.factor_raw


def test_the_shift_follows_the_run_before_the_short_run():
    """A run of 2-3 of the sampled level after La of the other, a transition
    next: the kernel's mean phase -0.51 (La 1), +0.23 (2), +0.87 to +1.20
    samples (3 to 7); the model -0.55 / +0.36 / +0.84 to +1.07. Over all
    histories the shift averages to zero (it is relative to the lock)."""
    cfg = _preset(0.012, 0.03)
    pp = st.run_statistical(cfg, channel=ChannelModel.from_config(cfg)).extras["pattern_phase"]
    n_hist = pp.history.shape[1]
    lbla = _run_lengths(pp.history)
    opp = ~pp.next_same

    def mean_shift(la):
        m = opp & np.isin(lbla[:, 0], (2, 3)) & (lbla[:, 1] == la) & (lbla[:, 0] + la < n_hist)
        return float(pp.shift[m].mean())

    assert mean_shift(1) < -0.3, mean_shift(1)
    assert 0.1 < mean_shift(2) < 0.6, mean_shift(2)
    assert 0.6 < mean_shift(3) < mean_shift(5) < 1.3, (mean_shift(3), mean_shift(5))
    assert abs(float(pp.shift.mean())) < 0.2      # the chain's own marginal, not quite centred
    # the conditional densities are densities on the grid, their mixture the stationary one
    du = float(pp.phase_grid[1] - pp.phase_grid[0])
    assert np.allclose(pp.cond_density.sum(axis=1) * du, 1.0, atol=1e-4)
    assert pp.density.sum() * du == pytest.approx(1.0, rel=1e-6)


def test_the_read_is_the_independent_one_times_the_factor(monkeypatch):
    cfg = _preset(0.012, 0.03)
    cm = ChannelModel.from_config(cfg)
    with_f = st.run_statistical(cfg, channel=cm)
    orig = st._pattern_phase_factor
    monkeypatch.setattr(st, "_pattern_phase_factor",
                        lambda *a, **k: dataclasses.replace(orig(*a, **k), factor=1.0))
    without = st.run_statistical(cfg, channel=cm)
    factor = with_f.extras["pattern_phase"].factor
    assert factor > 1.03
    assert with_f.ber / without.ber == pytest.approx(factor, rel=1e-9)
    assert with_f.ser / without.ser == pytest.approx(factor, rel=1e-9)


def test_a_loop_that_does_not_move_has_no_correlation(monkeypatch):
    """kp 0: the votes move nothing, every class keeps the stationary density,
    the two reads are one."""
    cfg = _preset(0.012, 0.03)
    cap = {}
    orig = st._pattern_phase_factor

    def spy(*a, **k):
        cap["a"], cap["k"] = a, k
        return orig(*a, **k)

    monkeypatch.setattr(st, "_pattern_phase_factor", spy)
    st.run_statistical(cfg, channel=ChannelModel.from_config(cfg))
    a = list(cap["a"])
    assert a[9] > 0.0           # kp [samples per vote]
    a[9] = 0.0
    k = dict(cap["k"], ki=0.0)  # and no integral path
    own = orig(*a, **k)
    assert np.ptp(own.shift) < 1e-4             # every class at the stationary density's mean
    # read through the DFE where it settles the two are not one even so: the
    # joint's taps and its classes' runs of errors, the engine's stand-in untouched
    assert 0.9 < own.factor < 1.1 and abs(own.factor - 1.0) > 1e-3, own.factor
    monkeypatch.setattr(spp, "_JOINT_DFE_WITHOUT_A_TONE", False)
    still = orig(*a, **k)                       # the switch is in the cache's key
    assert still.factor == pytest.approx(1.0, abs=1e-4)      # float32 chain
    assert still.read_joint == pytest.approx(still.read_indep, rel=1e-4)
    assert own.read_indep == still.read_indep


def test_the_fused_step_is_the_numpy_step_bit_for_bit(monkeypatch):
    """The chain's step as one loop (cdr/pattern_chain.py) gives the numpy
    step's arrays exactly: its pure-Python copy on a short chain here, the
    jitted one on the engine's own when numba is there. Without numba the
    engine runs the numpy step (invariant 4)."""
    from halo_serdes.cdr import pattern_chain as pc

    cfg = _preset(0.012, 0.03)
    cap = {}
    orig = st._pattern_phase_factor

    def spy(*a, **k):
        cap["a"], cap["k"] = a, k
        return orig(*a, **k)

    monkeypatch.setattr(st, "_pattern_phase_factor", spy)
    st.run_statistical(cfg, channel=ChannelModel.from_config(cfg))
    a, k = cap["a"], cap["k"]
    runs = [(dict(k, n_hist=4, n_steps=4), pc.chain_step_py)]
    if pc.chain_step is not None:
        runs.append((dict(k), pc.chain_step))
    for kw, kern in runs:
        st._PATTERN_PHASE_CACHE.clear()
        ref = orig(*a, **kw, kernel="numpy")
        st._PATTERN_PHASE_CACHE.clear()
        got = orig(*a, **kw, kernel=kern)
        assert got.steps == ref.steps
        assert np.array_equal(got.cond_density, ref.cond_density)
        assert np.array_equal(got.density, ref.density)
        assert got.factor == ref.factor and got.factor_marginal == ref.factor_marginal
    # and with the vote tables read at a moved phase (a tone drives the chain)
    tone = (0.05 * cfg.osr, 1.0 / 9.0)
    runs = [(dict(k, n_hist=4, tone=tone, tone_windows=2), pc.chain_step_py)]
    if pc.chain_step is not None:
        runs.append((dict(k, n_hist=6, tone=tone, tone_windows=3), pc.chain_step))
    for kw, kern in runs:
        st._PATTERN_PHASE_CACHE.clear()
        ref = orig(*a, **kw, kernel="numpy")
        st._PATTERN_PHASE_CACHE.clear()
        got = orig(*a, **kw, kernel=kern)
        assert got.steps == ref.steps > 0
        assert np.array_equal(got.cond_density, ref.cond_density)
        assert np.array_equal(got.density, ref.density)
        assert got.factor_raw == ref.factor_raw
    # ... and with the far history's two fields carried round the cycle
    # (``n_field``) and the votes' source into them (the step alone, on the
    # mass through other tables): they are run once the cycle has closed, so
    # more steps than with the three left out under a tone
    runs = [(dict(k, n_hist=2, tone=tone, tone_windows=20), pc.chain_step_py)]
    if pc.chain_step is not None:
        runs.append((dict(k, n_hist=6, tone=tone, tone_windows=12), pc.chain_step))
    for kw, kern in runs:
        st._PATTERN_PHASE_CACHE.clear()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(spp, "_UNDER_A_TONE_TOO", False)
            bare = orig(*a, **kw, kernel=kern)
        st._PATTERN_PHASE_CACHE.clear()
        ref = orig(*a, **kw, kernel="numpy")
        st._PATTERN_PHASE_CACHE.clear()
        got = orig(*a, **kw, kernel=kern)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(spp, "_VOTES_SEE_FAR", False)
            st._PATTERN_PHASE_CACHE.clear()
            assert orig(*a, **kw, kernel=kern).read_joint != got.read_joint
        assert bare.converged and got.steps == ref.steps > bare.steps
        assert got.read_joint == ref.read_joint != bare.read_joint
        assert np.array_equal(got.density, ref.density)
    st._PATTERN_PHASE_CACHE.clear()


def test_it_applies_to_nrz_with_a_dfe_under_a_bang_bang_loop_only():
    pam4 = cb.load_preset("PAM4 32G mixed-signal")
    assert st.run_statistical(pam4, channel=ChannelModel.from_config(pam4)).extras["pattern_phase"] is None
    adc = cb.load_preset("PAM4 224G ADC (106 GBd)")
    assert st.run_statistical(adc).extras["pattern_phase"] is None
    cfg = _preset(0.015, 0.04)
    no_dfe = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, dfe=dataclasses.replace(cfg.rx.dfe, n_taps=0)))
    assert st.run_statistical(no_dfe, channel=ChannelModel.from_config(no_dfe)).extras["pattern_phase"] is None
    assert st.run_statistical(cfg, channel=ChannelModel.from_config(cfg)).extras["pattern_phase"] is not None


@pytest.mark.needs_jit
def test_two_engines_agree_where_the_loop_errs_on_its_own_data():
    """Invariant 3 at the point the residual was registered from: NRZ 16G at
    15 mV + 0.04 UI, on independent random data -- what this engine models
    (on PRBS31 the free-running kernel errs 1.16x more here and up to 4x more
    at 8 mV, ROADMAP P3 #15). Two seeds of 1M symbols (about 90 errors); five
    seeds of 1.6M read the engine 0.95x with the factor (0.81x without).
    2026-11-02 (ROADMAP P2 #44): the factor 1.06, the read before it higher;
    the five seeds read 1.00x. 2026-12-26 (ROADMAP P2 #45, the joint read
    through the receiver's own DFE): the factor 0.99; eight seeds of 1.6M
    (515 errors after the first 400k) read the engine 0.97x, 1.04x as it
    was."""
    cfg = _preset(0.015, 0.04, n_symbols=1_000_000)
    cm = ChannelModel.from_config(cfg)
    n_err = n_chk = 0
    for seed in (3, 4):
        symbols = np.random.default_rng(1000 + seed).integers(0, 2, cfg.sim.n_symbols)
        t = run_time_link(dataclasses.replace(cfg, sim=dataclasses.replace(cfg.sim, seed=seed)),
                          channel=cm, symbols=symbols)
        n_err += t.ber.n_errors
        n_chk += t.ber.n_checked
    assert n_err > 50, n_err
    s = st.run_statistical(cfg, channel=cm)
    ratio = s.ber / (n_err / n_chk)
    assert 0.7 < ratio < 1.5, (ratio, s.ber, n_err)
    assert 0.93 < s.extras["pattern_phase"].factor < 1.05


def test_crosstalk_is_noise_to_the_factor_too(monkeypatch):
    """The aggressors' variance goes into the factor's Gaussian rest, of the
    votes and of the decisions alike (example 44's NRZ 28G lanes read
    1.23-1.32x the time engine without it). NRZ 16G at 12 mV + 0.03 UI, 2 FEXT
    + 2 NEXT, on independent data: the factor 1.35 quiet, 1.25 / 1.32 at -27 /
    -33 dB (skew 0.5 UI), and the engine 1.05 / 1.07x the time engine with
    it, 0.84 / 0.81x without (two seeds of 400k symbols, 13257 / 260
    errors). 2026-11-02, the detector reading the data samples' signs
    (ROADMAP P2 #44): the factor 1.21 quiet, 1.24 / 1.29 with the aggressors
    -- their variance now raises it -- and the engine 1.05 / 1.09x the time
    engine with it, 0.85 / 0.85x without (13633 / 304 errors, the lock-seeded
    DFE).

    2026-12-26 (ROADMAP P2 #45), the joint read through the receiver's own
    DFE: the aggressors' pulses outlast a symbol, so their ISI at one symbol
    and at the next are not two draws (correlation +0.33 to +0.49 here) and
    what pushed a symbol over helps the one across the transition. Errors
    per fresh one in the time engine (4 seeds of 1.2M, after the first
    quarter): 1.07 at -33 dB, the model 1.07 -- 1.17 with the aggressors
    drawn afresh; at -27 dB 1.22 at most (errors 60 symbols apart run
    together), 1.16 and 1.36. The factor 1.09 quiet, 1.23 / 1.18 with the
    aggressors; the engine 1.06 / 1.03x the time engine (60745 / 1335
    errors), 1.24 / 1.14x without the covariance."""
    from halo_serdes.config.schema import CrosstalkConfig
    cfg = _preset(0.012, 0.03)
    quiet = st.run_statistical(cfg, channel=ChannelModel.from_config(cfg)).extras["pattern_phase"].factor
    assert quiet > 1.03, quiet
    cap = {}
    orig = st._pattern_phase_factor

    def spy(*a, **k):
        cap["xtalk_var"] = k.get("xtalk_var")
        return orig(*a, **k)

    monkeypatch.setattr(st, "_pattern_phase_factor", spy)
    loud = dataclasses.replace(cfg, crosstalk=CrosstalkConfig(n_fext=2, n_next=2, coupling_db=-27.0, seed=1, skew_ui=0.5))
    with_x = st.run_statistical(loud, channel=ChannelModel.from_config(loud)).extras["pattern_phase"].factor
    assert cap["xtalk_var"] is not None
    assert 1.1 < with_x < 1.45 and abs(with_x / quiet - 1.0) > 0.01, (with_x, quiet)
    # the variance the closure reports is of the couplings' size, not zero
    v = np.asarray(cap["xtalk_var"](np.arange(4.0)))
    assert np.all(v > (0.005) ** 2), v
    # and one symbol on: the same pulses, most of them still there
    v_1 = np.asarray(cap["xtalk_var"](np.arange(4.0), 1))
    assert np.all(v_1 > 0.2 * v) and np.all(v_1 < 0.7 * v), v_1 / v
    monkeypatch.setattr(spp, "_FOLLOW_REST", False)
    fresh = st.run_statistical(loud, channel=ChannelModel.from_config(loud)).extras["pattern_phase"].factor
    assert 1.1 < fresh / with_x < 1.3, (fresh, with_x)


def test_the_models_own_read_is_the_engines_before_the_factor():
    """The factor is a ratio of the model's reads, so the model's bathtub has
    to be the engine's: with the edge-jitter tables read in their bin order
    (this symbol, next, previous) and the error-propagation chain, its
    independent read is 0.92 / 0.99 / 0.98x the engine's read before the
    factor at 12 / 15 / 18 mV (0.3-0.6x with the bins swapped, which is what
    the 2-3.5x gap of cairn/DSP发端与PR.md §33 was)."""
    for noise, rj in ((0.015, 0.04), (0.018, 0.06)):
        cfg = _preset(noise, rj)
        s = st.run_statistical(cfg, channel=ChannelModel.from_config(cfg))
        pp = s.extras["pattern_phase"]
        before = s.ber / pp.factor
        assert 0.8 < pp.read_indep / before < 1.2, (noise, pp.read_indep, before)


def test_the_joint_is_read_through_the_dfe_where_it_settles():
    """ROADMAP P2 #45. A sign-sign DFE puts each tap where its error's sign is
    as often with the symbol as against it -- a balance of medians over the
    hunting phase and its classes, not the cursor's mean. The time engine on
    the NRZ 16G preset (8 seeds of 1M symbols, taps x level over the second
    half): 36.79 / 17.57 / 12.02 / 8.13 mV with no tone, the lock's cursors
    35.85 / 17.39 / 11.34 / 8.23. Solved on the chain's joint: within 0.2 mV
    (the phase's marginal alone leaves tap 3 0.5 mV short: that part is the
    classes'). The joint is read through them, with no tone
    (``test_deep_the_factor_follows_the_long_run_classes_tails``) and under
    one (``test_the_presets_read_under_a_tone_is_the_kernels``)."""
    cfg = cb.load_preset("NRZ 16G mixed-signal")
    lock_mv = np.array([35.85, 17.39, 11.34, 8.23])
    pp = st.run_statistical(cfg, channel=ChannelModel.from_config(cfg)).extras["pattern_phase"]
    taps = pp.dfe_taps * 1e3
    assert np.max(np.abs(taps - [36.79, 17.57, 12.02, 8.13])) < 0.2, taps
    assert 0.7 < taps[0] - lock_mv[0] < 1.2 and 0.4 < taps[2] - lock_mv[2] < 0.9, taps
    # a DFE that does not adapt stays where it was put: the lock's cursors
    fixed = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, dfe=dataclasses.replace(cfg.rx.dfe, adapt="none")))
    assert st.run_statistical(fixed, channel=ChannelModel.from_config(fixed)).extras["pattern_phase"].dfe_taps is None
    # ... and errs less for it. The time engine at 12 mV with no tone, 120
    # paired seeds of 1.6M: 1.088x the errors with the DFE adapting (its
    # taps 0.78 mV in all from where it was put); here 1.07
    ber = []
    for adapt in ("sign_sign", "none"):
        c = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, noise_rms=0.012,
                                                            dfe=dataclasses.replace(cfg.rx.dfe, adapt=adapt)))
        ber.append(st.run_statistical(c, channel=ChannelModel.from_config(c)).ber)
    assert 1.03 < ber[0] / ber[1] < 1.14, ber


@pytest.mark.needs_jit
def test_the_presets_read_under_a_tone_is_the_kernels(monkeypatch):
    """ROADMAP P2 #45, the gap at the preset's 3 mV. Time engine, 0.1 UI at
    150 MHz, 8 seeds of 1M independent symbols, after the first quarter:
    1.459e-5 (87 errors, 49 of them fresh -- none in the four symbols
    before). Until 2026-12-26 the engine read 0.29x that. The taps where they
    settle (x1.5), each fresh error's own run (1.76-2.43 errors per fresh one
    in the kernel; 1.9 here, the two-state chain 1.25) and two more symbols
    of history under a tone at this noise: 0.77x. What is left is the run of
    12 symbols and more before the errors, which the classes do not hold.
    The kernel's taps there: 37.48 / 17.80 / 12.05 / 8.29 mV.
    2026-12-27: with what the no-tone read has brought under the tone and
    every edge at its own offset 0.76x -- 0.86x against 40 seeds (1.289e-5,
    294 errors)."""
    cfg = cb.load_preset("NRZ 16G mixed-signal")
    cfg = dataclasses.replace(cfg, tx=dataclasses.replace(cfg.tx, clock=dataclasses.replace(
        cfg.tx.clock, sj_ui=0.1, sj_freq=150e6)))
    cm = ChannelModel.from_config(cfg)
    td = 1.459e-5
    new = st.run_statistical(cfg, channel=cm)
    pp = new.extras["pattern_phase"]
    assert pp.converged and pp.history.shape[1] == st._TONE_CHAIN_HISTORY_DEEP == 10
    assert 0.55 < new.ber / td < 1.1, new.ber / td
    assert np.max(np.abs(pp.dfe_taps * 1e3 - [37.48, 17.80, 12.05, 8.29])) < 0.25, pp.dfe_taps
    monkeypatch.setattr(spp, "_SETTLE_DFE", False)
    monkeypatch.setattr(spp, "_FOLLOW_ERRORS", False)
    monkeypatch.setattr(spp, "_UNDER_A_TONE_TOO", False)
    monkeypatch.setattr(spp, "_EDGES_OWN_OFFSET", False)
    monkeypatch.setattr(st, "_TONE_CHAIN_HISTORY_DEEP", 8)
    old = st.run_statistical(cfg, channel=cm)
    assert old.extras["pattern_phase"].history.shape[1] == 8
    assert old.ber / td < 0.4 and pp.factor > 2.0 * old.extras["pattern_phase"].factor
    # at 16 mV the far cursors are small against the noise: 8 symbols, as before
    loud = dataclasses.replace(cfg, rx=dataclasses.replace(cfg.rx, noise_rms=0.016))
    assert st.run_statistical(loud, channel=cm).extras["pattern_phase"].history.shape[1] == 8


def test_the_far_history_leans_where_the_loop_is_late():
    """ROADMAP P2 #45, the read with no tone. Where the loop is late the
    symbols beyond the classes' window are not as likely either way -- the
    votes that took it there were cast on them -- and their ISI has a mean
    the read took as zero. NRZ 16G at 8 mV + 0.019 UI, the time engine's
    slicer input against the 12-symbol table (60 seeds of 1.6M, weighted by
    the table's error probability): +0.65 / +0.91 / +0.81 / +0.99 / +1.00 mV
    at 4-5 ... 8-9 samples late, +0.84 over them. The chain's own fields,
    40 symbols on: +0.70 / +0.83 / +0.93 / +0.99 / +0.98, +0.95. Over all
    the mass it is nothing (the symbols are independent), and with it the
    read falls 14 %.
    2026-12-27, the votes' source: the fields also take in the votes cast
    after a symbol has left the window (its cursor at the vote's samples
    times the tables' slopes) -- +0.68 / +0.80 / +0.89 / +0.92 / +0.89,
    +0.83 over them, and the read 3.5 % up."""
    cfg = _preset(0.008, 0.019)
    cm = ChannelModel.from_config(cfg)
    ber, tr = {}, {}
    for far in (True, False):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(spp, "_FAR_HISTORY", far)
            tr[far] = {}
            mp.setattr(spp, "_PATTERN_PHASE_TRACE", tr[far])
            ber[far] = st.run_statistical(cfg, channel=cm).ber
    us = np.asarray(tr[True]["us"])
    far_mean = np.asarray(tr[True]["far_mean"], dtype=float)           # [V], (class, phase)
    mass = np.asarray(tr[True]["pc_raw"], dtype=float)
    mass /= mass.sum()
    assert abs(float(np.sum(mass * far_mean))) < 1e-6
    assert float(np.sqrt(np.sum(mass * far_mean ** 2))) > 3e-4
    w = mass * np.asarray(tr[False]["p_num_raw"], dtype=float)         # the errors, before it is applied
    by_band = [float(np.sum(w[:, m] * far_mean[:, m]) / np.sum(w[:, m])) * 1e3
               for m in ((us >= lo) & (us < lo + 1.0) for lo in (4, 5, 6, 7, 8))]
    assert np.max(np.abs(np.array(by_band) - [0.65, 0.91, 0.81, 0.99, 1.00])) < 0.2, by_band
    assert 0.8 < ber[True] / ber[False] < 0.92, ber
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(spp, "_VOTES_SEE_FAR", False)
        tr_0 = {}
        mp.setattr(spp, "_PATTERN_PHASE_TRACE", tr_0)
        ber_0 = st.run_statistical(cfg, channel=cm).ber
    late = us >= 5.0
    lean, lean_0 = (float(np.sum(w[:, late] * np.asarray(f, dtype=float)[:, late]) / np.sum(w[:, late])) * 1e3
                    for f in (far_mean, tr_0["far_mean"]))
    assert 0.04 < lean_0 - lean < 0.2 and 0.7 < lean < 0.95, (lean, lean_0)
    assert 1.01 < ber[True] / ber_0 < 1.07, (ber, ber_0)
    # the two-decay fit of the cursors beyond the window, which the tone-driven
    # chain carries its fields with: within 3 % of the largest of them
    (r_1, r_2), amps = tr[True]["far_fit"]
    c_far = np.asarray(tr[True]["c_far"], dtype=float)
    m_far = np.arange(c_far.shape[0], dtype=float)
    fit = amps[0][None, :] * r_1 ** m_far[:, None] + amps[1][None, :] * r_2 ** m_far[:, None]
    i_lock = int(np.argmin(np.abs(us)))
    assert np.max(np.abs(fit - c_far)[:, i_lock]) < 0.03 * np.max(np.abs(c_far[:, i_lock]))


def test_a_tone_going_to_nothing_reads_as_no_tone(monkeypatch):
    """ROADMAP P2 #45. A tone of 0.002 UI moves nothing, and the preset
    reads 2.95e-8 under it, 2.84e-8 with none (x1.04; x1.02-1.04 at 8-20
    mV): the tone-driven read has what the no-tone read has (the next
    symbol's rest after an error; the far history, as two decaying fields
    carried round the cycle with the votes' source into them; the held
    taps' place), and what it has beyond that -- every edge at its own
    offset -- is nothing at no tone. As first merged the three were left
    out under a tone (``_UNDER_A_TONE_TOO``) and the read stepped up where
    one came on: x1.75 at 3 mV, x1.56 / 1.43 / 1.22 / 1.12 at 8 / 12 / 16 /
    20 mV."""
    base = cb.load_preset("NRZ 16G mixed-signal")
    cm = ChannelModel.from_config(base)
    toned = dataclasses.replace(base, tx=dataclasses.replace(base.tx, clock=dataclasses.replace(
        base.tx.clock, sj_ui=0.002, sj_freq=150e6)))
    none = st.run_statistical(base, channel=cm).ber
    shipped = st.run_statistical(toned, channel=cm).ber
    assert shipped == pytest.approx(none, rel=0.06), (shipped, none)
    monkeypatch.setattr(spp, "_EDGES_OWN_OFFSET", False)
    assert st.run_statistical(toned, channel=cm).ber == pytest.approx(shipped, rel=0.005)
    monkeypatch.setattr(spp, "_UNDER_A_TONE_TOO", False)
    first = st.run_statistical(toned, channel=cm).ber
    assert 1.45 < first / none < 2.0, (first, none)


def test_under_a_tone_every_edge_sits_at_its_own_offset():
    """ROADMAP P2 #45. The chain moves a symbol and its neighbours by the
    offset of the edge that starts it; the edge that ends it is a symbol
    further round the tone. Below the loop's bandwidth the loop is late
    where the data is moving early, so the edge ahead -- the one a late
    sample is close to -- is earlier still: 0.1 UI at 150 MHz, the time
    engine's samples rebuilt with every edge at its own offset, weighted by
    the errors: -0.72 / -0.73 / -0.59 / -0.57 mV at 7-8 ... 10-11 samples
    late (40 seeds of 1M at 3 mV); here -0.72 / -0.69 / -0.63 / -0.55.
    Above it the loop does not follow and the sign turns, with a spread
    several times the mean: 1 GHz +1.08 / +1.06 mV at 5-6 / 6-7 samples
    measured, +1.17 / +0.98 here, spread 4-5 mV. Read here at 12 mV (a
    shorter window, a faster run): the same at 150 MHz, +0.74 at 1 GHz, the
    errors there being other classes'."""
    base = cb.load_preset("NRZ 16G mixed-signal")
    base = dataclasses.replace(base, rx=dataclasses.replace(base.rx, noise_rms=0.012))
    cm = ChannelModel.from_config(base)

    def run(freq, edges=True):
        cfg = dataclasses.replace(base, tx=dataclasses.replace(base.tx, clock=dataclasses.replace(
            base.tx.clock, sj_ui=0.1, sj_freq=freq)))
        tr = {}
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(spp, "_EDGES_OWN_OFFSET", edges)
            if edges:
                mp.setattr(spp, "_PATTERN_PHASE_TRACE", tr)
            return st.run_statistical(cfg, channel=cm).ber, tr

    def by_band(tr, bands):
        us = np.asarray(tr["us"])
        w = np.asarray(tr["pc_raw"], dtype=float) * np.asarray(tr["p_num_raw"], dtype=float)
        out = []
        for lo in bands:
            m = (us >= lo) & (us < lo + 1.0)
            out.append([float(np.sum(w[:, m] * np.asarray(tr[k])[:, m]) / np.sum(w[:, m])) * 1e3
                        for k in ("edge_shift", "edge_sd")])
        return np.array(out)

    ber, tr = run(150e6)
    low = by_band(tr, (7, 8, 9, 10))
    assert np.max(np.abs(low[:, 0] - [-0.72, -0.73, -0.59, -0.57])) < 0.15, low
    assert np.all((low[:, 1] > 0.4) & (low[:, 1] < 0.9)), low
    # over all the mass it is small (-0.03 mV): it is where the loop is late
    mass = np.asarray(tr["pc_raw"], dtype=float)
    assert abs(float(np.sum(mass * tr["edge_shift"]) / mass.sum())) < 1e-4
    without, _ = run(150e6, edges=False)
    assert 1.03 < ber / without < 1.3, (ber, without)
    _, tr = run(1e9)
    high = by_band(tr, (5, 6))
    assert np.all((high[:, 0] > 0.4) & (high[:, 0] < 1.4)), high
    assert np.all((high[:, 1] > 3.0) & (high[:, 1] < 6.5)), high
