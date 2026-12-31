"""Parameter-sweep / projection computations for the study tabs.

Each runs the statistical engine (tens of ms a point), pure FEC formulas,
behavioral COM, fixed-point datapath *replay* on already-captured ADC codes
(no engine re-run) or, for JTOL, short time-domain runs: 0.5-20 s for a
study; the deep-BER JTOL's few dozen statistical runs with a tone take
longer. Results are cached per run id so switching away and back is instant;
between engine runs a study passes a ``checkpoint`` where a client that
runs it in the background (``api.start_task``) can abandon it.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses

import numpy as np

from halo_serdes.channel import ChannelModel
from halo_serdes.config import LinkConfig

_CACHE: dict[tuple, object] = {}
_ORDER: list[tuple] = []
_MAX = 64


#: the running study's cancel check (``cancellable``); None outside one
_CHECK: contextvars.ContextVar = contextvars.ContextVar("study_check", default=None)


def checkpoint() -> None:
    """A point between a study's engine runs where it may be abandoned:
    calls the check ``cancellable`` installed, which raises to stop."""
    check = _CHECK.get()
    if check is not None:
        check()


@contextlib.contextmanager
def cancellable(check):
    """Run the studies inside under ``check`` (called at each
    ``checkpoint``; it raises to abandon the study, which caches nothing)."""
    token = _CHECK.set(check)
    try:
        yield
    finally:
        _CHECK.reset(token)


def _cached(key, fn):
    """``fn()`` memoised under ``key`` in a bounded cache (studies are seconds
    of work and every tab switch asks again)."""
    if key in _CACHE:
        return _CACHE[key]
    val = fn()
    _CACHE[key] = val
    _ORDER.append(key)
    while len(_ORDER) > _MAX:
        _CACHE.pop(_ORDER.pop(0), None)
    return val


def _stat_ber(cfg: LinkConfig, channel=None, xtalk_pulses=None) -> float:
    """Statistical BER of ``cfg``; an ADC receiver gets the MMSE FFE for
    this channel (a sweep changes the channel, so a time run's taps would
    be the wrong ones) -- see ``runner.stat_equaliser``."""
    from halo_serdes.engine.statistical import run_statistical

    from .runner import stat_equaliser
    checkpoint()
    if channel is None:
        channel = ChannelModel.from_config(cfg)
    taps, pre = stat_equaliser(cfg, channel)
    return run_statistical(cfg, channel=channel, xtalk_pulses=xtalk_pulses,
                           ffe_taps=taps, ffe_pre=pre).ber


def _reach(sweep: dict, measure, tol: float):
    """Where the pre-FEC BER crosses KP4's threshold (post-KP4 1e-15), or None.

    ``sweep`` maps the swept length to (x, BER); a copy is refined around the
    crossing (``fec.refine``, at most four more points) so the plotted series
    keep their grid. Interpolating log post-FEC BER between grid points, as
    this did until 2026-10-09, leans towards the worse point."""
    from halo_serdes.fec import fec_threshold, refine

    return refine(dict(sweep), measure, fec_threshold("kp4"), tol=tol, max_runs=4).value


# --- reach vs channel loss -------------------------------------------------

#: Why a study cannot run on a configuration, where the configuration alone
#: says so. One wording for the study's own refusal, the desktop's study tab
#: and the phone's note.
_NEEDS_ANALYTIC = ("{what} varies the analytic channel's length, and a Touchstone "
                   "file has no length to vary; set channel.kind = analytic and "
                   "run again.")
_NEEDS_ADC = ("fixed-point replay needs an ADC run (rx.arch = adc_dsp) — load "
              "the PAM4 224G ADC preset and Run.")
_NEEDS_OPTICS = ("{what} needs topology.optical.kind = vcsel_mmf or eml_smf; "
                 "this link is electrical.")


def unsupported(name: str, cfg: LinkConfig) -> str | None:
    """Why study ``name`` cannot run on ``cfg``, or ``None`` when it can.

    Known from the configuration, so a client can say it *before* anything
    runs: until 2026-12-30 the desktop's Reach tab on a Touchstone run offered
    its Run button, took seven seconds as a background job and then said
    "set channel.kind = analytic"; the phone's ``study`` call ran the
    statistical engine first to be told the same.
    """
    if name == "reach" and cfg.channel.kind != "analytic":
        return _NEEDS_ANALYTIC.format(what="The reach sweep")
    if name == "com" and cfg.channel.kind != "analytic":
        return _NEEDS_ANALYTIC.format(what="The COM sweep")
    if name == "fixedpoint" and cfg.rx.arch != "adc_dsp":
        return _NEEDS_ADC
    if name == "optical" and cfg.topology is None:
        return _NEEDS_OPTICS.format(what="The optical sweep")
    if name == "tdecq":
        if cfg.topology is None:
            return _NEEDS_OPTICS.format(what="TDECQ")
        if cfg.n_levels < 4:
            return ("TDECQ is defined for PAM transmitters (PAM4 per 802.3; "
                    "PAM6 / PAM8 by this project's convention), not NRZ.")
    return None


def reach_study(rec) -> dict:
    """Reach ladder: pre/post-FEC BER vs channel loss, and the KP4 1e-15 crossing.

    Sweeps the analytic channel length (Touchstone channels have no length to
    vary, so those return an ``error`` note the panel renders instead).
    """

    def compute():
        cfg = rec.cfg
        why = unsupported("reach", cfg)
        if why:
            return {"error": why}
        base = cfg.channel.length_m or 0.2
        lengths = np.linspace(0.6 * base, 1.9 * base, 8)
        from halo_serdes.fec import pre_to_post_fec_ber

        def measure(L):
            c = dataclasses.replace(cfg, channel=dataclasses.replace(
                cfg.channel, length_m=float(L)))
            cm = ChannelModel.from_config(c)
            return -cm.loss_at(cfg.f_nyquist), max(_stat_ber(c, cm), 1e-300)

        sweep = {float(L): measure(L) for L in lengths}
        loss = np.array([x for x, _ in sweep.values()])
        pre = np.array([b for _, b in sweep.values()])
        kp4 = np.array([pre_to_post_fec_ber(max(p, 1e-9), "kp4") for p in pre])
        kr4 = np.array([pre_to_post_fec_ber(max(p, 1e-9), "kr4") for p in pre])
        return {"loss": loss, "pre": pre, "kp4": kp4, "kr4": kr4,
                "reach_kp4": _reach(sweep, measure, tol=0.25)}
    return _cached(("reach", rec.id), compute)


# --- crosstalk sweep -------------------------------------------------------

def _without_crosstalk(cfg: LinkConfig) -> LinkConfig:
    """The run's link with its own crosstalk taken out: these sweeps set the
    aggressors themselves, and the baseline is the link without any."""
    from halo_serdes.config import CrosstalkConfig

    return dataclasses.replace(cfg, crosstalk=CrosstalkConfig()) if cfg.crosstalk.active else cfg


def crosstalk_study(rec) -> dict:
    """BER vs a common FEXT+NEXT coupling level (statistical engine).

    One aggressor of each kind is swept together; the no-crosstalk BER is
    returned as ``baseline`` for reference.
    """

    def compute():
        from halo_serdes.channel import synthetic_aggressor
        cfg = _without_crosstalk(rec.cfg)
        cm = ChannelModel.from_config(cfg)
        base = _stat_ber(cfg, cm)
        couplings = [-40, -34, -30, -26, -22, -18]
        ber = []
        for cdb in couplings:
            fext = synthetic_aggressor("fext", cdb, cfg.ui, cfg.dt, seed=11,
                                       modulation=cfg.modulation)
            nxt = synthetic_aggressor("next", cdb - 3, cfg.ui, cfg.dt, seed=22,
                                      modulation=cfg.modulation)
            xp = [fext.pulse(cfg.osr), nxt.pulse(cfg.osr)]
            ber.append(max(_stat_ber(cfg, cm, xtalk_pulses=xp), 1e-300))
        return {"coupling": np.array(couplings), "ber": np.array(ber),
                "baseline": max(base, 1e-300)}
    return _cached(("xtalk", rec.id), compute)


def multilane_study(rec) -> dict:
    """Margin vs number of aggressor lanes: ICN (~sqrt(N)) and 802.3 COM."""
    def compute():
        from halo_serdes.analysis.com import compute_com
        from halo_serdes.channel import aggressor_bank, icn_rms
        cfg = _without_crosstalk(rec.cfg)
        cm = ChannelModel.from_config(cfg)
        counts = [0, 1, 2, 4, 6, 8, 12]
        icn, com = [], []
        for nlane in counts:
            checkpoint()
            if nlane == 0:
                bank = []
            else:
                nf = (nlane + 1) // 2
                bank = aggressor_bank(nf, nlane - nf, -30.0, cfg.ui, cfg.dt,
                                      modulation=cfg.modulation, base_seed=1)
            pulses = [a.pulse(cfg.osr) for a in bank]
            icn.append(icn_rms(bank, cfg.osr, modulation=cfg.modulation) * 1e3)
            com.append(compute_com(cm, cfg, xtalk_pulses=pulses).com_db)
        return {"counts": np.array(counts, dtype=float),
                "icn_mv": np.array(icn), "com_db": np.array(com)}
    return _cached(("multilane", rec.id), compute)


# --- behavioral COM vs loss ------------------------------------------------

def com_study(rec) -> dict:
    """COM vs channel loss, both the faithful 802.3 93A/178A engine and the
    transparent RSS figure of merit, over the same analytic length sweep."""

    def compute():
        from halo_serdes.io import Com93a, NativeCom
        cfg = rec.cfg
        why = unsupported("com", cfg)
        if why:
            return {"error": why}
        rss = NativeCom(n_dfe=max(cfg.rx.dfe.n_taps, 1),
                        rx_ffe_taps=cfg.rx.ffe.n_pre + 1 + cfg.rx.ffe.n_post,
                        rx_ffe_pre=cfg.rx.ffe.n_pre)
        com93a = Com93a()   # faithful 802.3 93A/178A (EQ grid + PDF A_ni)
        base = cfg.channel.length_m or 0.2
        loss, comdb, com93 = [], [], []
        for L in np.linspace(0.5 * base, 2.0 * base, 9):
            checkpoint()
            c = dataclasses.replace(cfg, channel=dataclasses.replace(
                cfg.channel, length_m=float(L)))
            cm = ChannelModel.from_config(c)
            loss.append(-cm.loss_at(cfg.f_nyquist))
            comdb.append(rss.compute(cm, c).com_db)
            com93.append(com93a.compute(cm, c).com_db)
        return {"loss": np.array(loss), "com_db": np.array(comdb),
                "com_93a": np.array(com93)}
    return _cached(("com", rec.id), compute)


# --- FEC projection (config-independent) -----------------------------------

def fec_projection() -> dict:
    """KP4 / KR4 / concatenated post-FEC BER over a pre-FEC BER range.

    Config-independent (pure code geometry), so it is cached once globally.
    """

    def compute():
        from halo_serdes.fec import (
            concatenated_post_fec_ber, pre_to_post_fec_ber,
        )
        pre = np.logspace(-2, -5, 40)
        return {
            "pre": pre,
            "kp4": np.array([pre_to_post_fec_ber(p, "kp4") for p in pre]),
            "kr4": np.array([pre_to_post_fec_ber(p, "kr4") for p in pre]),
            "concat": np.array([concatenated_post_fec_ber(p, 255, 5) for p in pre]),
        }
    return _cached(("fec", "static"), compute)


# --- fixed-point word-length sweep (datapath replay) -----------------------

def fixedpoint_study(rec) -> dict:
    """BER wall vs fixed-point word length: replays the bit-true datapath at a
    range of weight widths against the float reference."""

    def compute():
        cfg = rec.cfg
        e = rec.sim.extras if rec.sim is not None else {}
        adc = e.get("adc")
        q = e.get("q_hist_head")
        if adc is None or q is None or rec.sim.ffe_taps is None:
            return {"error": _NEEDS_ADC}
        from halo_serdes.config.schema import NumericConfig, QFormat
        from halo_serdes.dsp.fixed_datapath import run_fixed_datapath

        codes = np.round(np.asarray(q) / adc.q_step - 0.5).astype(np.int64)
        levels = e["levels"]; n_pre = cfg.rx.ffe.n_pre
        wide = NumericConfig(ffe_weight=QFormat(20, 16), dfe_weight=QFormat(20, 16))
        # a partial-response link replays its own slicer, on the target it
        # ended on (2026-11-03; the replay took the delta target only before)
        pr_kw = dict(pr=cfg.pr, pr_target=e.get("pr_target"), precode=cfg.precode)

        def user(dec):
            # a precoded link's slicer decides line symbols, and on the
            # composite slicer one that differs from the reference's leaves
            # every later estimate off by +-e, alternating -- which the user
            # symbols (x[k] + x[k-1]) mod N cancel. Compared raw, a 12-bit
            # replay of precoded duobinary read 0.6-0.8 mismatch (2026-11-03)
            if not cfg.precode:
                return dec
            from halo_serdes.core.mapping import unprecode_1plusd
            return unprecode_1plusd(dec, levels.size)

        dec_ref, *_ = run_fixed_datapath(codes, rec.sim.ffe_taps, rec.sim.dfe_taps,
                                         levels, n_pre, wide, adc.cfg.fullscale,
                                         adc.cfg.n_bits, **pr_kw)
        dec_ref = user(dec_ref)
        wls = [4, 5, 6, 7, 8, 10, 12]
        mism = []
        for wl in wls:
            checkpoint()
            num = NumericConfig(ffe_weight=QFormat(wl, wl - 2),
                                dfe_weight=QFormat(wl, wl - 2))
            dec, *_ = run_fixed_datapath(codes, rec.sim.ffe_taps, rec.sim.dfe_taps,
                                         levels, n_pre, num, adc.cfg.fullscale,
                                         adc.cfg.n_bits, **pr_kw)
            mism.append(max(float(np.mean(user(dec) != dec_ref)), 1e-6))
        return {"wl": np.array(wls), "mismatch": np.array(mism)}
    return _cached(("fixed", rec.id), compute)


# --- jitter tolerance (JTOL) ------------------------------------------------

def jtol_study(rec) -> dict:
    """Jitter tolerance: tolerated SJ amplitude vs frequency at a BER threshold
    (binary search per frequency; capped symbol count to stay interactive)."""

    def compute():
        import numpy as _np

        from halo_serdes.analysis import jitter_tolerance, jtol_mask
        cfg = rec.cfg
        # reduced-fidelity sweep for GUI responsiveness (each point is a full
        # time-domain run x binary search); raise n_symbols in scripts.
        freqs = _np.array([1e6, 5e6, 2e7, 5e7, 1e8, 2e8, 4e8])
        channel = ChannelModel.from_config(cfg)
        tol = []
        for f in freqs:         # one at a time: each is its own search, and a cancel point
            checkpoint()
            tol.append(jitter_tolerance(cfg, [f], ber_threshold=1e-3, amp_lo=0.05,
                                        amp_hi=4.0, iters=4, channel=channel,
                                        n_symbols=min(cfg.sim.n_symbols, 12000)).tol_ui[0])
        mask = jtol_mask(freqs, lf_max_ui=4.0, f_corner=3e6, hf_floor_ui=0.15)
        return {"freqs": freqs, "tol_ui": _np.array(tol), "mask": mask, "threshold": 1e-3}
    return _cached(("jtol", rec.id), compute)

#: The statistical JTOL's thresholds: a deep pre-FEC figure and the
#: classic 1e-12 no simulation here reaches.
JTOL_STAT_THRESHOLDS = (1e-6, 1e-12)


def jtol_stat_study(rec) -> dict:
    """Jitter tolerance at deep thresholds from the statistical engine, which
    takes the tone through the loop's error response (2026-11-01).

    The time-domain study above stops at BER 1e-3 because a short run cannot
    count further; this one reads 1e-6 and 1e-12 the same way at every
    point (``jitter_tolerance_levels``). Its loop is linear: ``slew_ui`` is
    the amplitude past which a bang-bang loop follows the tone at more than
    0.4 of its slew (``stat_loop.tone_slew_limit_ui``, at the loop's gain
    without a tone) -- above that line the read can be optimistic (NaN for
    a Mueller-Muller loop, which is linear). Same frequencies and mask as
    the time study, so the two lay over each other. An ADC receiver takes
    the time run's FFE when the record has one, else the MMSE starting FFE
    (``runner.stat_equaliser``).
    """

    def compute():
        from halo_serdes.analysis import jitter_tolerance_levels, jtol_mask
        from halo_serdes.cdr.linear import LoopParams
        from halo_serdes.engine.stat_loop import tone_slew_limit_ui
        from halo_serdes.engine.statistical import run_statistical

        from .runner import stat_equaliser
        cfg = rec.cfg
        freqs = np.array([1e6, 5e6, 2e7, 5e7, 1e8, 2e8, 4e8])
        channel = ChannelModel.from_config(cfg)
        taps, pre = stat_equaliser(cfg, channel, getattr(rec, "sim", None))
        slew = np.full(freqs.size, np.nan)
        if cfg.rx.arch != "adc_dsp":
            checkpoint()
            base = run_statistical(cfg, channel=channel, ffe_taps=taps, ffe_pre=pre)
            sol = base.extras.get("clock_loop")
            if sol is not None:
                slew = tone_slew_limit_ui(LoopParams.from_config(cfg), sol.k_pd, freqs)
        res = jitter_tolerance_levels(cfg, freqs, JTOL_STAT_THRESHOLDS, amp_lo=0.01,
                                      amp_hi=4.0, rtol=0.1, channel=channel, ffe_taps=taps,
                                      before_run=checkpoint)
        mask = jtol_mask(freqs, lf_max_ui=4.0, f_corner=3e6, hf_floor_ui=0.15)
        return {"freqs": freqs, "tol_1e6": res[0].tol_ui, "tol_1e12": res[1].tol_ui,
                "slew_ui": slew, "mask": mask}
    return _cached(("jtol_stat", rec.id), compute)


#: How each study's flat result should be plotted.
#:
#: The studies return ``{name: array}`` with no indication of which key is the
#: x axis or which axes are logarithmic, so every client would otherwise guess
#: — and two clients would guess differently. This is the same reasoning as
#: ``config_bridge.SECTIONS``: presentation metadata belongs next to whatever
#: produces the data, not copied into each UI.
#:
#: Always a *list* of panels, because a single study can produce series in
#: different units (multilane yields both mV and dB, which share no axis).

# --- optical topology: reach over fibre length, retimed or not --------------

def optical_study(rec) -> dict:
    """Post-KP4 BER against fibre length for the configured optical topology,
    and for the same link cut by a retimer at the module's ingress and egress.

    Statistical engine throughout: the configured topology runs as one link,
    the retimed one as three segments combined as 1 - prod(1 - p_i)
    (``engine/cascade.py``). An ADC receiver gets the MMSE starting FFE the
    time engine would open with. Declines a link without ``topology``.
    """

    def compute():
        import dataclasses as dc

        from halo_serdes.engine.cascade import run_cascade_statistical
        from halo_serdes.fec import pre_to_post_fec_ber

        cfg = rec.cfg
        why = unsupported("optical", cfg)
        if why:
            return {"error": why}
        base = cfg.topology.optical.length_m or 100.0
        lengths = np.linspace(0.3 * base, 3.0 * base, 8)

        def measurer(retimer):
            def measure(L):
                checkpoint()
                top = dc.replace(cfg.topology, retimer=retimer,
                                 optical=dc.replace(cfg.topology.optical, length_m=float(L)))
                return float(L), max(run_cascade_statistical(dc.replace(cfg, topology=top)).stat_ber, 1e-300)
            return measure

        as_is, retimed = measurer("none"), measurer("both")
        sweep = {float(L): as_is(L) for L in lengths}
        sweep_ret = {float(L): retimed(L) for L in lengths}
        pre = np.array([b for _, b in sweep.values()])
        pre_ret = np.array([b for _, b in sweep_ret.values()])
        kp4 = np.array([pre_to_post_fec_ber(max(p, 1e-9), "kp4") for p in pre])
        kp4_ret = np.array([pre_to_post_fec_ber(max(p, 1e-9), "kp4") for p in pre_ret])
        return {"length_m": lengths, "pre": pre, "pre_retimed": pre_ret,
                "kp4": kp4, "kp4_retimed": kp4_ret,
                "reach_m": _reach(sweep, as_is, tol=0.05 * base),
                "reach_m_retimed": _reach(sweep_ret, retimed, tol=0.05 * base),
                "retimer": cfg.topology.retimer}
    return _cached(("optical", rec.id), compute)



# --- optical transmitter: TDECQ against ER and laser bandwidth ---------------

def _tdecq_settings(cfg) -> dict:
    """Reference equaliser by lane rate: 5 taps at 100G/lambda, 15 taps with
    up to 3 precursors and the 1-tap DFE at 200G/lambda (802.3dj)."""
    if cfg.symbol_rate < 80e9:
        return dict(n_taps=5, pre_options=(1, 2))
    return dict(n_taps=15, pre_options=(1, 2, 3), dfe=True)


def tdecq_value(cfg, n_symbols: int = 8191):
    """TDECQ of the configured transmitter after its fibre (TP2 + the "D")."""
    import dataclasses as dc

    checkpoint()

    from halo_serdes.analysis.tdecq import tdecq
    from halo_serdes.core.mapping import level_probabilities
    from halo_serdes.engine.optical_stage import transmitter_power

    # PRBS13Q is PAM4's symbol pattern; PAM6 / PAM8 take the bit pattern
    pattern = "prbs13q" if cfg.modulation == "pam4" else "prbs13"
    c = dc.replace(cfg, sim=dc.replace(cfg.sim, n_symbols=n_symbols, pattern=pattern))
    power, line = transmitter_power(c, include_seg_a=False, through_fibre=True)
    return tdecq(power, c.dt, c.symbol_rate, line, n_levels=c.n_levels,
                 level_probs=level_probabilities(c.modulation), **_tdecq_settings(c))


def tdecq_study(rec) -> dict:
    """TDECQ of the configured optical transmitter (after its fibre, laser
    RIN included, host trace excluded) against extinction ratio and laser
    bandwidth, with the configured point and the curve's R_LM. PAM4 per
    802.3; PAM6 / PAM8 by the project's convention (analysis/tdecq.py);
    not NRZ (that would be TDEC, a different procedure)."""

    def compute():
        import dataclasses as dc

        from halo_serdes.optical import optical_rlm

        cfg = rec.cfg
        why = unsupported("tdecq", cfg)
        if why:
            return {"error": why}
        opt = cfg.topology.optical

        def at(**kw):
            """TDECQ with the configured optics changed by ``kw``."""
            c = dc.replace(cfg, topology=dc.replace(cfg.topology, optical=dc.replace(opt, **kw)))
            return tdecq_value(c).tdecq_db

        er = np.linspace(max(2.0, opt.er_db - 2.0), opt.er_db + 2.0, 5)
        bw = opt.f_r_hz * np.array([0.7, 0.85, 1.0, 1.2, 1.45])
        here = tdecq_value(cfg)
        return {"er_db": er, "tdecq_er": np.array([at(er_db=float(e)) for e in er]),
                "bw_ghz": bw / 1e9, "tdecq_bw": np.array([at(f_r_hz=float(b)) for b in bw]),
                "tdecq_db": here.tdecq_db, "rlm": here.rlm, "ceq": here.ceq,
                "oma_dbm": float(10 * np.log10(here.oma_outer_w * 1e3)),
                "curve_rlm": optical_rlm(opt, n_levels=cfg.n_levels)}
    return _cached(("tdecq", rec.id), compute)


# --- one link, several draws ------------------------------------------------

#: Seeds the draw-spread study runs, and its symbols per seed: eight short
#: time-domain runs, so a phone gets through them in a minute or two.
SEEDS_N = 8
SEEDS_SYMBOLS = 40_000


def seeds_study(rec) -> dict:
    """The time engine at ``SEEDS_N`` seeds against the statistical engine.

    The seed sets the noise and every per-link draw (ADC lane mismatch,
    comparator offsets), so with mismatch each seed is a different chip;
    the statistical engine is the average over draws. ``ber`` is per seed,
    ``pooled`` and ``stat`` are drawn as flat lines across them."""

    def compute():
        from halo_serdes.analysis import seed_spread

        cfg = rec.cfg
        n = min(int(cfg.sim.n_symbols), SEEDS_SYMBOLS)
        sp = seed_spread(cfg, range(1, SEEDS_N + 1), n_symbols=n,
                         channel=ChannelModel.from_config(cfg), checkpoint=checkpoint)
        k = sp.seeds.size
        return {"seed": sp.seeds.astype(float), "ber": sp.ber,
                "errors": sp.n_errors.astype(float),
                "pooled": np.full(k, sp.pooled_ber),
                "stat": np.full(k, sp.stat_ber if sp.stat_ber is not None else np.nan),
                "symbols": np.full(k, float(n))}
    return _cached(("seeds", rec.id), compute)


STUDY_PLOTS: dict[str, list[dict]] = {
    "reach": [{"x": "loss", "y": ["pre", "kp4", "kr4"],
               "x_label": "Nyquist loss [dB]", "y_label": "BER", "y_log": True}],
    "crosstalk": [{"x": "coupling", "y": ["ber"],
                   "x_label": "coupling", "y_label": "BER", "y_log": True}],
    "multilane": [
        {"x": "counts", "y": ["icn_mv"],
         "x_label": "aggressors", "y_label": "ICN [mV]", "y_log": False},
        {"x": "counts", "y": ["com_db"],
         "x_label": "aggressors", "y_label": "COM [dB]", "y_log": False},
    ],
    "com": [{"x": "loss", "y": ["com_db", "com_93a"],
             "x_label": "Nyquist loss [dB]", "y_label": "COM [dB]",
             "y_log": False}],
    "jtol": [{"x": "freqs", "y": ["tol_ui", "mask"],
              "x_label": "SJ frequency [Hz]", "y_label": "tolerated SJ [UI]",
              "x_log": True, "y_log": True}],
    "jtol_stat": [{"x": "freqs", "y": ["tol_1e6", "tol_1e12", "slew_ui", "mask"],
                   "x_label": "SJ frequency [Hz]", "y_label": "tolerated SJ [UI]",
                   "x_log": True, "y_log": True}],
    "fec": [{"x": "pre", "y": ["kp4", "kr4", "concat"],
             "x_label": "pre-FEC BER", "y_label": "post-FEC BER",
             "x_log": True, "y_log": True}],
    # `wl`/`mismatch`, not `bits`/`ser`. The first version of this spec named
    # keys this study does not return, and it went unnoticed because it is the
    # one study that declines every config without an ADC run — so the check
    # that compares a spec against real data skipped it. The panel would have
    # rendered empty on exactly the configs where it works.
    "fixedpoint": [{"x": "wl", "y": ["mismatch"],
                    "x_label": "weight word length [bits]",
                    "y_label": "decision mismatch vs float", "y_log": True}],
    "optical": [{"x": "length_m", "y": ["kp4", "kp4_retimed"],
                 "x_label": "fibre length [m]", "y_label": "post-KP4 BER", "y_log": True}],
    "seeds": [{"x": "seed", "y": ["ber", "pooled", "stat"],
               "x_label": "seed", "y_label": "BER", "y_log": True}],
    "tdecq": [{"x": "er_db", "y": ["tdecq_er"],
               "x_label": "extinction ratio [dB]", "y_label": "TDECQ [dB]", "y_log": False},
              {"x": "bw_ghz", "y": ["tdecq_bw"],
               "x_label": "laser bandwidth / f_r [GHz]", "y_label": "TDECQ [dB]",
               "y_log": False}],
}


#: Human-readable title and one-line blurb per study.
#:
#: Beside ``STUDY_PLOTS`` for the same reason: a client that had to name these
#: itself would either duplicate the wording or invent its own, and the two UIs
#: would drift. The blurb is what someone reads to decide whether a sweep is
#: worth the wait, so it says what varies, not what the function is called.
STUDY_LABELS: dict[str, tuple[str, str]] = {
    "reach": ("Reach ladder",
              "Pre- and post-FEC BER against channel loss. Analytic channels "
              "only — a Touchstone file has no length to sweep."),
    "crosstalk": ("Crosstalk",
                  "BER against a common FEXT+NEXT coupling level, one "
                  "aggressor of each kind."),
    "multilane": ("Multi-lane",
                  "ICN and 802.3 COM against the number of aggressor lanes."),
    "com": ("COM vs loss",
            "The 802.3 93A engine and the transparent RSS figure of merit "
            "over one length sweep, so the two can be compared directly."),
    "jtol": ("Jitter tolerance",
             "Tolerated sinusoidal jitter against frequency, with the mask. "
             "Binary search per point — the slowest sweep here."),
    "jtol_stat": ("Jitter tolerance, deep BER",
                  "Tolerated sinusoidal jitter at BER 1e-6 and 1e-12 from the "
                  "statistical engine, with the mask and the line past which a "
                  "bang-bang CDR is slew-limited (the read there can be "
                  "optimistic). About 40 statistical runs: one to two minutes on a "
                  "desktop, about five on an NRZ link with a DFE and a bang-bang "
                  "CDR (each tone is driven through the pattern-phase chain); "
                  "longer on a phone."),
    "fec": ("FEC projection",
            "KP4, KR4 and concatenated post-FEC BER over a pre-FEC range. "
            "Config-independent, so it needs no run."),
    "fixedpoint": ("Fixed point",
                   "The BER wall against datapath word length, replayed "
                   "bit-true against the float reference. Needs a time-domain "
                   "run, so it is the slowest to start."),
    "seeds": ("Draw spread",
              "The time engine at eight seeds against the statistical engine. The "
              "seed sets the noise and every per-link draw (ADC lane mismatch, "
              "comparator offsets), so with mismatch each seed is another chip: "
              "compare the pooled line, not one seed, with the statistical one; "
              "eight chips are a small sample, so the pooled line itself can sit a "
              "factor of a few off. Eight short time-domain runs."),
    "tdecq": ("TDECQ",
              "The optical transmitter's TDECQ (after its fibre, laser RIN in) "
              "against extinction ratio and laser bandwidth. Needs "
              "topology.optical set and PAM4; about ten measurements."),
    "optical": ("Optical reach",
                "Post-KP4 BER against fibre length for the configured optical "
                "topology, and for the same link with a DSP retimer at the "
                "module's ingress and egress. Needs topology.optical set."),
}
