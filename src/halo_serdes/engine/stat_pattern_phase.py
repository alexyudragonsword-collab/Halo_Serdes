"""The statistical engine's pattern-phase factor (``PatternPhase``).

A free-running bang-bang loop's phase depends on the data it was driven by,
and that data is the data its samples are weakest on: the factor is the
joint read over the phase-independent one, from per-history conditional
phase densities propagated through the loop's votes (``cdr.pattern_chain``).
Part of ``engine.statistical`` (split out 2026-10-30; the names are
importable from there as before).
"""

from __future__ import annotations

from dataclasses import dataclass

import collections
import hashlib

import numpy as np

from ..cdr.linear import lock_offset_samples
from ..core.waveform import Waveform


#: symbols of history the pattern-phase read conditions on (2^n histories)
_PATTERN_HISTORY = 12


@dataclass(frozen=True)
class PatternPhase:
    """How much more a free-running bang-bang loop's errors read than the
    phase-independent bathtub, because the data that drives its phase late
    is the data its samples are weakest on (``_pattern_phase_factor``).

    ``factor``: the joint read over the independent one, what the engine
    multiplies its smeared read by. ``shift``: per history, the loop's mean
    phase given it [samples, late positive]; ``history`` the symbols before
    the one sampled (column ``k - 1`` is symbol ``i - k``, +1 the sampled
    symbol's own level), ``next_same`` whether the symbol after it is too.
    ``read_joint`` / ``read_indep``: the two reads of the model behind the
    factor -- its own Gaussian-residual bathtub, not the engine's.
    """

    factor: float
    shift: np.ndarray
    history: np.ndarray
    next_same: np.ndarray
    read_joint: float
    read_indep: float
    #: the phase grid [samples from the lock] and each class's conditional
    #: density on it (float32, classes x grid), the class mixture being the
    #: stationary density; ``marginal_error`` is how far the propagated
    #: mixture sat from it before that correction (max relative deviation
    #: where the density is above 1e-6 of its peak)
    phase_grid: np.ndarray | None = None
    cond_density: np.ndarray | None = None
    marginal_error: float = 0.0
    #: the votes' own stationary density on ``phase_grid`` (the class
    #: mixture at the chain's fixed point, before the scaling onto p0)
    density: np.ndarray | None = None
    #: the joint over the independent read before the floor at 1, and the
    #: chain's iterations and whether its tails converged within them
    factor_raw: float = 1.0
    steps: int = 0
    converged: bool = True
    #: the chain's own marginal read against the engine's density, without
    #: the classes' correlation (``density`` in place of the class
    #: densities): a lane on another lane's clock (``own_clock=False``)
    factor_marginal: float = 1.0
    #: where a sign-sign DFE's taps settle on the chain's joint [V] (the
    #: joint is read through them under a tone, see ``_pattern_phase_factor``),
    #: or None: no adaptation, fixed limits, or the balance not found
    dfe_taps: np.ndarray | None = None


#: the joint read's own DFE (see ``_pattern_phase_factor``): the taps where a
#: sign-sign loop settles, and each class's own run of errors. Off, the
#: read until 2026-12-26 (the tests' comparison)
_SETTLE_DFE = True
_FOLLOW_ERRORS = True
#: ... with the next symbol seeing what made this one err: the ISI from
#: beyond the window, the edge the two share, the aggressors' ISI
#: (``follow_rest``). Off: the next symbol's rest taken fresh (PR #154)
_FOLLOW_REST = True
#: the joint read with no tone: each class's ISI from beyond the window at
#: its mean given the phase too (``_pattern_phase_factor``, the far history)
_FAR_HISTORY = True
#: ... over this many symbols beyond the window
_FAR_HISTORY_LAGS = 40
#: the model's held taps where the engine's held curve has them (the sample
#: nearest the lock) rather than at the lock between two samples
_HELD_TAPS_AS_THE_ENGINE = True
#: those three under a tone as well, so that the tone-driven read is the
#: read with no tone as the tone goes to nothing (within 4 %). Off as first
#: merged (PR #155): with the three alone it read 0.79x the time engine
#: over 15 long references at 0.05-0.125 UI against 0.96x without, the two
#: below not being in the model; with them 0.89x
#: (``_pattern_phase_factor``, ROADMAP P2 #45)
_UNDER_A_TONE_TOO = True
#: under a tone every edge sits at its own offset, not the sampled symbol's
#: (``_pattern_phase_factor``, the edges' own offsets)
_EDGES_OWN_OFFSET = True
#: the votes see the symbols beyond the window: what the far history's
#: fields take in from the votes cast after a symbol has left the window
#: (``_pattern_phase_factor``, the votes' source), with a tone or without
_VOTES_SEE_FAR = True
#: under a tone the far history's fields are warmed until what they started
#: without has decayed to this (``_pattern_phase_factor``; 1e-4 moves the
#: preset's reads by under 1e-5 of themselves)
_FAR_WARM = 1e-2
#: the joint read's own DFE without a tone too (off as first merged, PR #154:
#: with the taps alone the read ran higher still, ``_pattern_phase_factor``)
_JOINT_DFE_WITHOUT_A_TONE = True


def _tone_period(f_cyc: float, min_symbols: int = 48, rel_tol: float = 5e-3,
                 max_cycles: int = 32) -> tuple[int, int]:
    """A tone of ``f_cyc`` cycles a symbol as ``q`` cycles in ``p`` whole
    symbols: the fewest cycles that give at least ``min_symbols`` symbols
    with the frequency within ``rel_tol``, else the closest of up to
    ``max_cycles``. 150 MHz at 16 GBd is (107, 1), 0.3 % off; 600 MHz
    (80, 3) and 1 GHz (48, 3), exact."""
    best = None
    for q in range(1, max_cycles + 1):
        p = int(round(q / f_cyc))
        if p < 2 * q + 1:
            continue                                  # under two symbols a cycle
        err = abs(q / p - f_cyc) / f_cyc
        if p >= min_symbols and err <= rel_tol:
            return p, q
        if best is None or err < best[0] - 1e-12:
            best = (err, p, q)
    if best is None:
        raise ValueError(f"a tone of {f_cyc} cycles a symbol is at or above Nyquist")
    return best[1], best[2]


_PATTERN_PHASE_TRACE: dict | None = None     # probes: a dict here receives the propagation's internals
#: results of ``_pattern_phase_factor`` by a digest of their inputs, most
#: recent last (about 2 MB each: the class densities)
_PATTERN_PHASE_CACHE: "collections.OrderedDict[str, PatternPhase]" = collections.OrderedDict()
_PATTERN_PHASE_CACHE_SIZE = 8


def _pattern_phase_factor(pulse: Waveform, pulse_pd: Waveform, osr: int, lock: float,
                          noise_sigma: float, swing: float, n_dfe: int, u: np.ndarray,
                          density: np.ndarray, kp: float,
                          edge_jitter=None, xtalk_var=None, edge_jitter_ui: float = 0.0,
                          n_hist: int = _PATTERN_HISTORY, step: float = 0.5,
                          n_pre: int = 24, n_post: int = 64, n_steps: int = 600,
                          tol: float = 1e-3, onto_p0: bool | None = None, trust: float = 1e-3,
                          ki: float = 0.0, second_order: bool = True,
                          kernel="auto", tone: tuple[float, float] | None = None,
                          tone_windows: int = 16, dfe_taps=None, dfe_adapts: bool = False,
                          level_adapts: bool = True, held_offset=None) -> PatternPhase:
    """The pattern-phase factor of a bang-bang loop on NRZ with a held DFE.

    The smear reads the bathtub as if the sampling phase and the data were
    independent. They are not: the loop's phase at symbol ``i`` is the sum
    of its last votes (``kp`` samples each), and a vote is the sign of an
    edge sample whose ISI the symbols around that edge set -- a long run of
    the opposite level before a short run delays the first crossing out of
    it, so those edges vote late; the same run's postcursors beyond the
    DFE's taps pull the short run's data samples toward the opposite level,
    so the last symbol of the short run, sampled late in front of its own
    transition, is where the free-running loop errs. On the NRZ 16G preset
    at 12 mV + 0.03 UI the kernel's errors sat 2.0x above its own phase
    histogram times the held curve, in the symbols ending a run of 2-3
    after a run of 6 or more of the other level (0.5 % of the symbols, a
    third of the errors); binned by pattern class and phase the joint read
    was 2.01x the independent one (1.40x at 15 mV / 0.04 UI, 1.15x at
    18 mV / 0.06 UI), and so was the free-running BER against this engine
    (2.27 / 1.44 / 1.03x; ROADMAP P3 #13).

    Every history of ``n_hist`` symbols before the sampled one (and the
    symbol after it) is taken as one class. Its phase density is the
    loop's own Markov chain at its fixed point: the state is the class,
    the phase and whether the previous data sample's raw sign was its
    symbol's; a step appends a symbol and casts the edge's vote as the
    kernel does -- where the two raw data samples' signs differ, late or
    early by the edge sample's sign against the old one's, each sign a
    Gaussian about its conditioned cursors on the detector's pulse,
    smoothed over the transmitter's edge jitter. The sign tables are the
    kernel's with its loop frozen at +2 to +8 samples within 0.02 in every
    class; the chain is its own Monte Carlo within 10 % per class. Until
    2026-10-25 the class density was the stationary one shifted by the
    class's mean vote bias; that is right to 0.2 samples in the mean but
    light in the tail where it matters (ROADMAP P3 #14).

    ``ki`` > 0: the loop's integral path rides along as a moment closure --
    every state also carries its mass times the integrator's mean, which a
    vote steps by +-``ki``, and each symbol the mass moves by the
    integrator's mean at its phase (over the classes; it remembers further
    back than the window). With it the chain's own marginal is the phase
    on random data and is read as is: against the kernel fed independent
    symbols, RMS within 0.02 samples and P(phase > 6.5 samples) within 5 %
    at 10 / 9 / 8 / 6 / 3 mV, the far late tail (> 8.5) 1.2-2.9x heavy;
    without it the tail beyond 8.5 samples is 50x light at 8 mV. ``ki`` 0
    (or ``onto_p0``): only the chain's class posterior is placed on the
    engine's ``density``, frozen beyond the phases where the chain carries
    ``trust`` of it (the 2026-10-26 P3 #14 form, which matched PRBS31's
    tail by the coincidence of p0's lying between the two patterns').
    ``PatternPhase.density`` is the chain's own marginal, ``marginal_error``
    how far it sits from ``density``.

    Each class's errors at each phase: the data sample's conditioned
    cursors on the receiver's pulse, the DFE's taps held at the lock (for
    the joint read: where they settle, see below), the
    transmitter's edge jitter from the engine's own per-phase tables
    (``edge_jitter(offset)``, the own two edges exact) and the rest
    Gaussian, with the engine's error-propagation chain; the model's own
    bathtub is the engine's held curve within 0.87-1.05x at every phase and
    ``read_indep`` is that read, a self-check against the engine's read
    before the factor. ``factor`` is the class-weighted joint read over the
    same classes read with the stationary density (below 1 where that
    density's tails run heavy, see there), 1 where the chain does not
    converge: 1.35 / 1.18 / 1.05x on the three points above and 1.35 /
    1.27 / 1.13 / 0.80 / 0.44x at 10 / 9 / 8 / 6 / 3 mV -- the engine then
    0.92 / 0.95 / 1.05x and 1.05 / 0.93 / 0.88 / 1.09x the kernel's on
    independent symbols (3 mV: no kernel error in 20 seeds, consistent).
    ``second_order``: the integrator's push as Lax-Wendroff fluxes; the
    first-order move diffuses the phase, and the factor read 1.71 / 1.32 /
    1.17 at 8 mV on 0.5 / 0.25 / 0.125-sample grids against 1.13 / 1.08 /
    1.07 with it. ``xtalk_var(pos, lag=0)``: the
    aggressors' ISI variance [V^2] at absolute waveform positions ``pos``
    (the victim pulse's time origin; ``lag=1``: its covariance with their
    ISI a symbol later, for the errors that follow an error), added to the data and edge samples'
    Gaussian rest -- crosstalk is noise to both the detector's votes and
    the decisions (NRZ 16G at 12 mV with 2 FEXT + 2 NEXT at -27 / -33 dB:
    the factor 1.26 / 1.36, the engine 1.06 / 1.10x the kernel on
    independent symbols, 0.84 / 0.81x without it). ``step``: the phase grid [samples], rounded to a
    whole fraction of ``kp`` so a vote moves whole bins; ``n_steps`` /
    ``tol``: the chain's iteration budget and its stopping change of the
    marginal, relative to itself wherever the engine's density is above
    1e-6 of its peak (the tails converge last and set the factor).

    ``tone`` = (amplitude [samples], cycles a symbol): one sinusoidal jitter
    tone on either clock, driven through the chain (2026-12-26, ROADMAP P2
    #45; see the comment at the loop). ``density`` is then the density the
    engine's read was taken over, its hunting swung by what the loop leaves
    of the tone, and the factor the chain's cycle-averaged joint over that
    read -- the tone's following, its residue and the classes' correlation
    under it all the chain's own. NRZ 16G on independent symbols, 0.05-0.1
    UI at 60 MHz-1 GHz and 0.1-0.3 UI at 20-30 MHz against 2-16 seeds of
    400k: the engine 0.75-1.18x the kernel at 16 mV (0.39-1.06x with the
    no-tone factor), 0.70-1.47x at 12 mV (0.21-1.00x), 0.77-0.97x at 20 mV
    (0.55-0.91x). At the preset's 3 mV, 8 seeds of 1M, the points not
    warned on: 0.19-0.65x (0.00-0.39x) -- the chain's phase
    density is the kernel's there (RMS 2.60 against 2.59 samples, the tails
    within 25 %) and what is left sits in the error table (see ROADMAP).
    A swing that takes the mass off the grid, like a mean that walks, is a
    slipping loop: not converged, factor 1. ``tone_windows``: the most
    periods of ``_tone_period`` walked.

    **The joint read's own DFE** (2026-12-26, ROADMAP P2 #45). ``read_indep``
    stands in for the engine's read: the taps at the lock's cursors, a wrong
    decision passed on through tap 1 whatever the class. Under a tone the
    joint is read through what the receiver does instead:

    * ``dfe_adapts``: the taps where a sign-sign DFE settles on the chain's
      joint (``settle_taps``; ``level_adapts``: the level its error is
      measured from follows too). ``PatternPhase.dfe_taps``; ``dfe_taps=``
      puts them there by hand.
    * the errors one error leaves behind it, per class: the next symbol's
      class with its margin moved the way this class's next symbol says.

    With both the NRZ 16G preset reads 0.95-1.17x the time engine at 16 mV
    (0.73-1.02x without; 0.05-0.2 UI at 20 MHz-1 GHz), 0.82-1.14x at 12 mV
    (0.56-0.75x), 0.68-1.59x at 6-8 mV (0.32-0.86x) and 0.77-1.09x at 3 mV
    (0.28-0.49x; 0.52-0.57x where the kernel slips in some seeds) -- 8 seeds
    of 1M independent symbols, the seeds without a slip, errors after the
    first quarter: the taps take 2-4e5 symbols to settle and the runs of
    4e5 the figures above come from read 10-30 % fewer errors. What is
    left: the errors sit after runs longer than the classes remember
    (ROADMAP P2 #45).

    **With no tone** (2026-12-26, after the above) the joint is read through
    the same DFE (``_JOINT_DFE_WITHOUT_A_TONE``; first the read was left as it was:
    it ran high in the deep and the settled taps alone took it higher, 8 mV
    + 0.019 UI of RJ 1.29x the time engine and 1.64x with them), and three
    more things the time engine was measured to do:

    * the symbol after an error sees what made this one err
      (``_FOLLOW_REST``, ``follow_rest``): the ISI from beyond the window
      against it across the transition, the shared edge, the aggressors'
      ISI (their pulses outlast a symbol: ``xtalk_var(pos, 1)``). Loop
      frozen 5-10 samples late at 8 mV + 0.019 UI: 1.00 / 1.02 / 1.09 /
      1.22 / 1.47 / 1.88 errors per fresh one, the table 1.01 / 1.04 /
      1.10 / 1.24 / 1.45 / 1.69 -- with the next symbol's rest taken fresh
      1.07 / 1.13 / 1.24 / 1.41 / 1.61 / 1.79, the two-state chain
      1.22-1.32 at every phase. 12 mV + 0.03 UI with 2 FEXT + 2 NEXT at
      -33 dB (lag-1 correlation +0.33 to +0.49): 1.07 measured, 1.07 here,
      1.17 with the aggressors drawn afresh.
    * the far history (``_FAR_HISTORY``): where the loop is late the
      symbols beyond the window are not as likely either way -- the votes
      that took it there were cast on them -- and their ISI has a mean the
      read took as zero. The chain holds it (the fields below): weighted
      by the errors, +0.71 to +1.01 mV at 4-9 samples late at 8 mV, the
      time engine's slicer input +0.65 to +1.00 mV (60 seeds of 1.6M).
      Without it the settled taps' table sat 0.9 mV under the time
      engine's margins where the errors are.
    * the held taps where the engine's held curve has them
      (``held_offset``, ``_HELD_TAPS_AS_THE_ENGINE``): the sample nearest
      the lock, 0.57 mV over four taps from the lock's own on this preset.
      ``read_indep`` is then the engine's read before the factor but for
      the linear interpolation of its curve (1.00-1.06x; 1.03-1.18x
      before), so the engine's read is the joint's.

    NRZ 16G, the engine against the time engine with no tone: 1.01x at
    20 mV, 1.10x at 16 mV, 1.03x at 12 mV, 1.17x at 8 mV + 0.019 UI of RJ
    (1.02 / 1.16 / 1.14 / 1.29x as it was; 1362 / 739 / 119 / 73 errors) and
    2.7e-8 against 11 errors in 9.1e8 symbols at the preset's 3 mV (1.2e-8;
    2.3e-8 as it was). What is left in the deep is the chain's late tail:
    at 3 mV 1.3 / 1.4 / 1.9x the time engine's beyond 8 / 9 / 10 samples
    (120 seeds of 1.6M), at 8 mV 1.1 / 1.3x beyond 8 / 9.

    With the votes' source below (2026-12-27) those read 1.01 / 1.11 /
    1.05 / 1.21x and 2.8e-8.

    Against a longer reference (31 errors in 1.99e9 symbols, 1.56e-8;
    2026-12-30) the preset's 2.84e-8 is 1.8x, in two parts. 18 % is the
    grid: 0.5 sample a bin reads 2.84e-8, 0.25 2.40e-8, 0.125 2.32e-8 --
    the integrator's push on a tail that falls 3x a bin (``second_order``
    carries too much there, an exponentially fitted flux too little; at
    12 mV and above halving the bin moves the read by under 1 %). The
    rest is the votes 6 / 7 / 8 samples late, 6 / 8 / 25 % more often
    late than the time engine's, step upon step: with those rates the
    time engine's the tail and the read are its own. The votes do not
    see the far history's fields (ROADMAP P2 #45).

    Under a tone the three are in as well (``_UNDER_A_TONE_TOO``; the far
    history carried round the cycle as two decaying fields, within
    0.01 mV of the exact ones), with two things more:

    * every edge at its own offset (``_EDGES_OWN_OFFSET``): the chain
      moves a symbol and its neighbours by the offset of the edge that
      starts it, but the edge that ends it is a symbol further round the
      tone. Where the loop is late it lags the tone -- the data is moving
      early -- so the edge ahead, the one a late sample is close to, is
      earlier still: the margin where the errors are is 0.55-0.72 mV less
      at 0.1 UI / 150 MHz (the time engine's own edges: 0.57-0.73 mV),
      +0.13 to +0.21 mV at 600 MHz (+0.06 to +0.23) and +1.0 to +1.2 mV
      at 1 GHz (+1.1), there with a spread of 4-5 mV as the tone's phase
      varies, which the read takes as a mixture.
    * the votes' source (``_VOTES_SEE_FAR``): the far history's fields
      also take in the votes cast after a symbol has left the window.
      First order; under a 150 MHz tone the field is still about half
      the time engine's at 8-12 samples late.

    The tone-driven read is then the no-tone read as the tone goes to
    nothing: 0.002 UI reads x1.02-1.04 at 3-20 mV (x1.75 / 1.56 / 1.43 /
    1.22 / 1.12 as first merged, the three left out under a tone). Over
    the 15 long references at 0.05-0.125 UI with every seed clean it
    reads 0.89x the time engine with a spread (std of ln) of 0.18,
    0.67-1.39x (0.96x, 0.21, 0.68-1.59x as it was; 0.79x with the three
    alone); against 40 seeds each at 0.1 UI: 3 mV 0.86 / 1.03 / 0.92x at
    150 / 300 / 1000 MHz (294 / 209 / 116 errors), 8 mV 0.73 / 1.12x at
    150 / 600 MHz (728 / 415), 12 mV 0.90x at 150 MHz (1300). What is
    left is at 150 MHz and below at 3-8 mV (0.67-0.76x): the far field.
    """
    from scipy.special import erf

    def ncdf(x):
        return 0.5 * (1.0 + erf(x / np.sqrt(2.0)))

    y = np.asarray(pulse.y, dtype=np.float64)
    peak = int(np.argmax(np.abs(y)))
    grid = np.arange(y.size, dtype=np.float64)

    def at(x):
        return np.interp(x, grid, y, left=0.0, right=0.0)

    y_e = np.asarray(pulse_pd.y, dtype=np.float64)
    peak_e = int(np.argmax(np.abs(y_e)))
    lock_e = lock_offset_samples(y_e, peak_e, osr, osr // 2)
    grid_e = np.arange(y_e.size, dtype=np.float64)

    def at_e(x):
        return np.interp(x, grid_e, y_e, left=0.0, right=0.0)

    u = np.asarray(u, dtype=np.float64)
    # the phase grid: a whole number of bins per vote, so a vote moves the
    # mass by whole bins (no interpolation diffusing it, step by step)
    n_sub = max(1, int(round(kp / step))) if kp > 0.0 else 1
    dus = kp / n_sub if kp > 0.0 else step
    us = np.arange(np.ceil(float(u.min()) / dus), np.floor(float(u.max()) / dus) + 1.0) * dus
    p0 = np.interp(us, u, np.asarray(density, dtype=np.float64))
    p0 = p0 / max(float(p0.sum() * dus), 1e-300)

    # the same inputs come back often (a sweep's repeated points, the API's
    # and the tests' reruns of one config: 84 of the first 110 calls in the
    # test suite) -- the result is a pure function of them, closures read
    # where they are used
    key = None
    if _PATTERN_PHASE_TRACE is None:
        h = hashlib.sha1()
        for arr_in in (pulse.y, pulse_pd.y, u, density, us):
            h.update(np.ascontiguousarray(np.asarray(arr_in, dtype=np.float64)).tobytes())
        h.update(repr((osr, float(lock), float(noise_sigma), float(swing), int(n_dfe), float(kp),
                       float(edge_jitter_ui), n_hist, step, n_pre, n_post, n_steps, tol, onto_p0,
                       trust, float(ki), second_order,
                       None if tone is None else (float(tone[0]), float(tone[1]), tone_windows),
                       None if dfe_taps is None else tuple(float(t) for t in dfe_taps),
                       bool(dfe_adapts), bool(level_adapts),
                       None if held_offset is None else float(held_offset), _SETTLE_DFE, _FOLLOW_ERRORS,
                       _FOLLOW_REST, _FAR_HISTORY, _FAR_HISTORY_LAGS, _UNDER_A_TONE_TOO, _VOTES_SEE_FAR, _EDGES_OWN_OFFSET, _FAR_WARM,
                       _JOINT_DFE_WITHOUT_A_TONE)
                      ).encode())
        if edge_jitter is not None:
            for off in sorted({int(np.rint(lock + uu)) for uu in us}):
                jit = edge_jitter(off)
                if jit is None:
                    h.update(b"none")
                    continue
                for part in (jit.sigma, jit.rest, jit.step, jit.phi, jit.weight,
                             0.0 if jit.phi_fall is None else jit.phi_fall,
                             0.0 if jit.shift is None else jit.shift):
                    h.update(np.ascontiguousarray(np.asarray(part, dtype=np.float64)).tobytes())
        if xtalk_var is not None:
            pk = int(np.argmax(np.abs(np.asarray(pulse.y))))
            for pos_k in (pk + lock + us, pk + lock + us - osr / 2.0):
                h.update(np.asarray(xtalk_var(pos_k), dtype=np.float64).tobytes())
            h.update(np.asarray(xtalk_var(pk + lock + us, 1), dtype=np.float64).tobytes())
        key = h.hexdigest()
        if key in _PATTERN_PHASE_CACHE:
            _PATTERN_PHASE_CACHE.move_to_end(key)
            return _PATTERN_PHASE_CACHE[key]

    toned = tone is not None and tone[0] > 0.0 and tone[1] > 0.0
    n = 2 ** n_hist
    hist = 1.0 - 2.0 * ((np.arange(n)[:, None] >> np.arange(n_hist)[None, :]) & 1)
    hist = np.concatenate([hist, hist])
    nxt = np.concatenate([np.ones(n), -np.ones(n)])
    n_cls = hist.shape[0]
    w_cls = 1.0 / n_cls
    ks = np.arange(1, n_hist + 1)
    k_rand = np.concatenate([np.arange(n_hist + 1, n_post + 1), -np.arange(2, n_pre + 1)])
    # --- the data sample at every phase: conditioned cursors, DFE held at the lock, rest Gaussian ---
    pos = peak + lock + us                                              # (n_phase,)
    c_post = at(pos[None, :] + ks[:, None] * osr)                      # (n_hist, n_phase)
    m_d = min(n_dfe, n_hist) if n_dfe > 0 else 0
    # held: the cursors where the engine's held curve took its taps (the
    # sample nearest the lock, ``held_offset`` from the peak), so that
    # ``read_indep`` is that curve's read; at the lock itself without it
    taps = at(peak + (lock if held_offset is None else float(held_offset)) + ks[:m_d] * osr)
    if dfe_taps is not None and m_d:
        taps = np.asarray(dfe_taps, dtype=np.float64)[:m_d]
    base_margin = swing * (at(pos)[None, :] + hist @ c_post + at(pos - osr)[None, :] * nxt[:, None])   # no DFE
    var_rest = noise_sigma ** 2 + swing ** 2 * np.sum(at(pos[None, :] + k_rand[:, None] * osr) ** 2, axis=0)
    if xtalk_var is not None:
        var_rest = var_rest + np.asarray(xtalk_var(pos), dtype=np.float64)
    kernels: dict = {}

    # --- what a symbol's error says about the next symbol's rest ---
    # The rest is taken fresh for every symbol, but two parts of it are
    # shared with the symbol before. The ISI from beyond the window: the
    # same symbols one cursor on (correlation ``rho``), against the next
    # symbol's level across a transition -- what pulled this one over pushes
    # the next one back. And the edge between the two: moved toward this
    # symbol's sample it is moved away from the next one's. A Gaussian part
    # G of the rest has E[G | error] = var(G) d ln P(error) / d margin
    # (Stein), so the next symbol's margin moves by that times the part's
    # weight in its own sample; the window's oldest symbol, which the next
    # class no longer holds, by its cursor. With the loop frozen 7 / 8
    # samples late on the NRZ 16G preset at 8 mV + 0.019 UI of RJ the symbol
    # after an error sat 6.6 / 5.8 mV further in (4.5 / 3.8 of it the far
    # ISI) and erred 0.076 / 0.174 of the time; with its rest taken fresh
    # 0.159 / 0.264 (354 / 1147 errors, 2026-12-26; 12 mV at 7: 0.180, 0.218)
    k_far = np.arange(n_hist + 1, n_post + 1)
    c_far = swing * at(pos[None, :] + k_far[:, None] * osr)                  # (n_far, n_phase)
    var_far = np.sum(c_far ** 2, axis=0)
    rho_far = np.sum(c_far[:-1] * c_far[1:], axis=0) / np.maximum(var_far, 1e-300)
    c_out = c_far[0]                                                          # the symbol leaving the window
    # the edge between this symbol and the next, one sample later: this
    # symbol's margin up by 2 swing h(pos - osr), the next one's down by
    # 2 swing h(pos), h the step response's slope (the pulse's, summed)
    k_sum = np.arange(0, n_post + 1)

    def slope(x):
        return np.sum(at(x[None, :] + 0.5 - k_sum[:, None] * osr)
                      - at(x[None, :] - 0.5 - k_sum[:, None] * osr), axis=0)

    edge_var = (float(edge_jitter_ui) * osr) ** 2
    edge_pair = -4.0 * swing ** 2 * slope(pos - osr) * slope(pos) * edge_var   # (n_phase,)
    # the aggressors' ISI at this symbol and at the next: their pulses last
    # more than a symbol, so the two are not independent draws
    cov_x = (np.asarray(xtalk_var(pos, 1), dtype=np.float64) if xtalk_var is not None
             else np.zeros(pos.shape))

    # the cursors beyond the window as two decays, a_1 rho_1^m + a_2 rho_2^m
    # (m = 0: the first one beyond): the rates fitted at the lock, the
    # weights at every phase. The tone-driven chain carries a field for each
    far_fit = None
    i_lk = int(np.argmin(np.abs(us)))
    if c_far.shape[0] >= 4 and float(var_far[i_lk]) > 0.0:
        m_far = np.arange(c_far.shape[0], dtype=np.float64)
        best = None
        for r_1 in (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9):
            for r_2 in (0.92, 0.94, 0.96, 0.97, 0.98, 0.99):
                basis = np.stack([r_1 ** m_far, r_2 ** m_far], axis=1)
                sol, *_ = np.linalg.lstsq(basis, c_far[:, i_lk], rcond=None)
                err = float(np.sum((basis @ sol - c_far[:, i_lk]) ** 2))
                if best is None or err < best[0]:
                    best = (err, r_1, r_2, basis)
        amps, *_ = np.linalg.lstsq(best[3], c_far, rcond=None)           # (2, n_phase)
        far_fit = ((best[1], best[2]), amps)

    def follow_rest(iu, dlog):
        """The next symbol's mean margin shift given this class erred [V]."""
        across = nxt < 0.0
        mu = (nxt * (rho_far[iu] * var_far[iu] + cov_x[iu]) * dlog
              + c_out[iu] * hist[:, n_hist - 1] * nxt)
        mu[across] += edge_pair[iu] * dlog[across]
        return mu

    def error_table(tap_vals, follow, shift=None, mix=None):
        """P(error | class, phase) with the DFE at ``tap_vals`` [cursor
        units], and the chance of an error given a wrong decision behind it.
        ``follow`` False: the previous decision fed back through tap 1
        either way, whatever the class (the engine's two-state chain).
        True: the class *after* this one, its margin moved by 2 tap 1 the
        way this class's next symbol says -- against it across a
        transition, for it without one. The fresh errors sit on a
        transition (the last symbol of a run, sampled late: every one of
        109 on the NRZ 16G preset at 3 mV under 0.1 UI of SJ), so the next
        symbol errs about every other time, not every fourth: the time
        engine 1.89 errors per fresh one, the two-state chain 1.25-1.35."""
        margin = base_margin - swing * (hist[:, :m_d] @ tap_vals)[:, None] if m_d else base_margin
        if shift is not None:
            margin = margin + shift
        # ``mix`` = (weights, offsets), each (k, class, phase): the margin is
        # a mixture, ``offsets`` [V] from the one above with ``weights``
        dev_max = float(np.max(np.abs(mix[1]))) if mix is not None else 0.0
        p_e = np.zeros((n_cls, us.size))
        p_w = np.zeros((n_cls, us.size))
        # a wrong previous decision feeds the wrong level back through tap 1: the
        # sample moves by 2 swing h1(lock) either way (the engine's two-state chain)
        step = 2.0 * swing * float(tap_vals[0]) if m_d else 0.0
        rest_too = follow and _FOLLOW_REST and (not toned or _UNDER_A_TONE_TOO)
        if follow:
            # the class after: its history is this one's and this symbol,
            # read against the next (bit q: the symbol q + 1 back differs)
            b = np.arange(n_cls) % n
            t = (np.arange(n_cls) >= n).astype(np.int64)
            after = ((b << 1) & (n - 1)) ^ (t * (n - 1))
            afters = (after, after + n)
        for iu, uu in enumerate(us):
            off_s = int(np.rint(lock + uu))
            jit = edge_jitter(off_s) if edge_jitter is not None else None
            m_u = margin[:, iu]
            # what this symbol's rest was, given that it erred, moves the
            # next one's (``follow_rest`` below): d ln P(error) / d margin
            dlog = np.zeros(n_cls)
            curves = {}
            if jit is None:
                s_tot = np.sqrt(max(var_rest[iu], (swing * 1e-6) ** 2))
                p_e[:, iu] = (ncdf(-m_u / s_tot) if mix is None
                              else np.sum(mix[0][:, :, iu] * ncdf(-(m_u[None, :] + mix[1][:, :, iu]) / s_tot), axis=0))
                if rest_too:
                    mg = np.linspace(m_u.min() - step - 6.0 * s_tot, m_u.max() + step + 6.0 * s_tot, 769)
                    pg = ncdf(-mg / s_tot)
                    for sp in (-1.0, 1.0):
                        for sn in (-1.0, 1.0):
                            curves[(sp, sn)] = (mg, pg)
                    dlog = np.interp(m_u, mg, np.gradient(np.log(np.maximum(pg, 1e-300)), mg))
                elif follow:
                    p_w[:, iu] = ncdf(-(m_u + step * hist[:, 0]) / s_tot)
                else:
                    p_w[:, iu] = 0.5 * (ncdf(-(m_u - step) / s_tot) + ncdf(-(m_u + step) / s_tot))
            else:
                # the own two edges' exact kernel per neighbour pattern, applied on a
                # grid of margins and read back per class (the grid on the noise, or
                # on the jitter itself where the receiver has none)
                dv = (noise_sigma if noise_sigma > 0.0 else max(float(np.max(jit.sigma)), swing * 1e-3)) / 6.0
                for sp in (-1.0, 1.0):
                    for sn in (-1.0, 1.0):
                        sel = (hist[:, 0] == sp) & (nxt == sn)
                        # the tables' bins run (this symbol, the next, the previous):
                        # _BINNED_NEIGHBOURS = (-1, 1) are cursor offsets, c(-1) is
                        # the symbol after this one. Read the other way round the
                        # classes that err most (a transition next, none before) got
                        # the weak kernel of the edge behind them, and the model's
                        # bathtub sat 2-3.5x under the engine's off the lock
                        combo = (1, int(sn > 0), int(sp > 0))
                        if (off_s, combo) not in kernels:
                            ker, lo = jit.kernel(combo, dv)
                            kernels[(off_s, combo)] = (ker, (lo + np.arange(ker.size)) * dv)
                        ker, x = kernels[(off_s, combo)]
                        s_tot = np.sqrt(var_rest[iu] + float(jit.rest[combo]) ** 2)
                        m_sel = m_u[sel]
                        pad = step + (6.0 * s_tot if rest_too else 0.0) + dev_max
                        mg = np.linspace(m_sel.min() - pad, m_sel.max() + pad, 769 if rest_too else 385)
                        pg = (ncdf(-(mg[:, None] + x[None, :]) / s_tot) * ker[None, :]).sum(axis=1)
                        if mix is None:
                            p_e[sel, iu] = np.interp(m_sel, mg, pg)
                        else:
                            p_e[sel, iu] = np.sum(mix[0][:, sel, iu] * np.interp(m_sel[None, :] + mix[1][:, sel, iu], mg, pg),
                                                  axis=0)
                        if rest_too:
                            curves[(sp, sn)] = (mg, pg)
                            dlog[sel] = np.interp(m_sel, mg, np.gradient(np.log(np.maximum(pg, 1e-300)), mg))
                        elif follow:
                            p_w[sel, iu] = np.interp(m_sel + step * hist[sel, 0], mg, pg)
                        else:
                            p_w[sel, iu] = 0.5 * (np.interp(m_sel - step, mg, pg) + np.interp(m_sel + step, mg, pg))
            if rest_too:
                # the next symbol's margin as the wrong decision and this
                # symbol's rest leave it, read on the next class's own curve
                mu = follow_rest(iu, dlog)
                for a_cls in afters:
                    m_a = m_u[a_cls] + step * hist[a_cls, 0] + mu
                    for (sp, sn), (mg, pg) in curves.items():
                        sel = (hist[a_cls, 0] == sp) & (nxt[a_cls] == sn)
                        p_w[sel, iu] += 0.5 * np.interp(m_a[sel], mg, pg)
        if follow and not rest_too:
            p_w = 0.5 * (p_w[afters[0]] + p_w[afters[1]])
        return p_e, p_w

    def with_propagation(p_e, p_w, follow=False):
        """``follow`` False: the chain over the marginal rates at each
        phase (ser / (1 - p_w + ser)), one factor per phase on every class
        -- per class, with ``p_w`` whatever the class, it overstates the
        lock point 1.6x. True: each class's own run of errors, one after
        the other with the chance its next symbol gives (``error_table``)."""
        if follow:
            return p_e / (1.0 - np.minimum(p_w, 0.9)), None
        pe_m = p_e.mean(axis=0)
        ep = 1.0 / np.maximum(1.0 - np.minimum(p_w.mean(axis=0), 0.99) + pe_m, 1e-9)
        return p_e * ep[None, :], ep

    margin = base_margin - swing * (hist[:, :m_d] @ taps)[:, None] if m_d else base_margin
    p_err, p_ep = error_table(taps, False)
    # DFE error propagation as the engine applies it
    if n_dfe > 0:
        if _PATTERN_PHASE_TRACE is not None:
            _PATTERN_PHASE_TRACE.update(p_err_raw=p_err.copy(), p_ep=p_ep.copy())
        p_err, ep = with_propagation(p_err, p_ep)
        if _PATTERN_PHASE_TRACE is not None:
            _PATTERN_PHASE_TRACE.update(ep=ep.copy())

    def settle_taps(w_joint):
        """Where a sign-sign DFE -- and the level it measures its error
        from -- settle on a joint (class, phase): each tap where the error's
        sign is as often with its symbol as against it. That is a balance of
        medians, not the cursor's mean over the phases: on the NRZ 16G
        preset tap 1 sits 0.94 mV above the lock's cursor with no tone, 1.63
        and 2.38 mV under 0.1 UI at 150 MHz and 1 GHz (the time engine;
        here 0.94 / 1.66 / 2.26), the cursor's mean 0.0-0.4. Diagonal
        Newton steps; (taps [cursor units], converged)."""
        hm = hist[:, :m_d]
        s_g = np.sqrt(np.maximum(var_rest, (swing * 1e-6) ** 2))[None, :]
        wj = np.asarray(w_joint, dtype=np.float64)
        wj = wj / wj.sum()
        w_v = swing * np.asarray(taps, dtype=np.float64).copy()
        lev = swing * float(at(peak + lock))
        for _ in range(200):
            z = (base_margin - (hm @ w_v)[:, None] - lev) / s_g
            sg = erf(z / np.sqrt(2.0)) * wj
            slope = float(np.sum(wj * np.exp(-0.5 * z * z) / s_g)) * np.sqrt(2.0 / np.pi)
            g = hm.T @ sg.sum(axis=1)
            g_l = float(sg.sum()) if level_adapts else 0.0
            if max(float(np.max(np.abs(g))), abs(g_l)) < 1e-7:
                return w_v / swing, True
            if not slope > 0.0:
                break
            w_v = w_v + 0.8 * g / slope
            lev = lev + 0.8 * g_l / slope
        return w_v / swing, False

    # --- the vote at the edge before the sampled symbol, as the kernel casts it ---
    # Edge between symbols i-2 and i-1: a vote where the two *raw* data
    # samples' signs differ (an isolated symbol after a long run of the other
    # level often reads as that level before the DFE and casts none: the
    # kernel's mean vote there was +0.55 against +1.00 for a vote on every
    # true transition), its sign the edge sample's against the old one's --
    # pd = (sgn y_old - sgn y_new) sgn y_edge / 2 with the three samples
    # independent Gaussians about their conditioned means (the receiver's
    # noise is band-limited to the baud, uncorrelated a UI or half a UI
    # apart), smoothed over the transmitter's edge jitter as the marginal
    # curve is. Measured against the kernel's votes with its loop frozen at
    # +2 / +4 / +6 / +8 samples, within 0.02 in every (run before, run after)
    # class and in the mean (-0.319 against -0.315 at +6).
    x_new = peak_e + lock_e + us - osr                                  # symbol i-1's data instant
    js = np.arange(-2, n_hist)                 # symbol i-1-j, from i+1 to i-n_hist
    cols = []
    for j in js:
        q = 1 + j
        cols.append(nxt if q == -1 else np.ones(n_cls) if q == 0 else hist[:, q - 1])
    cols = np.stack(cols, axis=1)                                         # (n_cls, n_j)
    j_rand = np.concatenate([-np.arange(3, n_pre + 1), np.arange(n_hist, n_post + 1)])
    xt_d = np.asarray(xtalk_var(pos), dtype=np.float64) if xtalk_var is not None else 0.0
    xt_e = (np.asarray(xtalk_var(peak + lock + us - osr / 2.0), dtype=np.float64)
            if xtalk_var is not None else 0.0)   # the aggressors half a UI before the data instant
    if edge_jitter_ui > 0.0 and us.size > 1:
        half_k = int(np.ceil(4.0 * edge_jitter_ui * osr / dus))
        k_jit = np.exp(-0.5 * (np.arange(-half_k, half_k + 1) * dus / (edge_jitter_ui * osr)) ** 2)
        k_jit /= k_jit.sum()
    else:
        k_jit = None

    def sign_table(x: np.ndarray, xt, deriv=False) -> np.ndarray:
        """E[sgn y] of the sample at absolute positions ``x`` (one per phase), per class
        (``deriv``: its slope against the sample's mean [1/V])."""
        mu = swing * (cols @ at_e(x[None, :] + ((1 + js) * osr)[:, None]))
        var = noise_sigma ** 2 + swing ** 2 * np.sum(at_e(x[None, :] + ((1 + j_rand) * osr)[:, None]) ** 2, axis=0) + xt
        sd = np.sqrt(np.maximum(var, (swing * 1e-6) ** 2))[None, :]
        t = (np.sqrt(2.0 / np.pi) / sd * np.exp(-0.5 * (mu / sd) ** 2) if deriv
             else erf(mu / (np.sqrt(2.0) * sd)))
        if k_jit is not None:
            from scipy.ndimage import convolve1d
            t = convolve1d(t, k_jit, axis=1, mode="nearest")
        return t.astype(np.float32)

    c_e = sign_table(x_new - osr / 2.0, xt_e)      # the edge sample
    a_new = sign_table(x_new, xt_d)                 # symbol i-1's data sample
    if _PATTERN_PHASE_TRACE is not None:
        _PATTERN_PHASE_TRACE.update(c_e=c_e, a_new=a_new, a_old=sign_table(x_new - osr, xt_d))

    # --- the joint of phase and pattern: the loop's own Markov chain, run to its fixed point ---
    # State: the class (the 12 symbols before the sampled one, and the one
    # after it, all relative to it), the phase, and whether the previous
    # data sample's raw sign was its symbol's -- the kernel reads that sign
    # twice, as the new side of one edge and the old side of the next, so
    # its votes come in pairs: an isolated symbol read right casts both
    # its edges' votes, read wrong neither. Both or neither doubles the
    # variance of the net vote where the two agree (late phases, where
    # both read early) and cancels it where they differ (early phases: the
    # edge into a short run votes late, the edge out of it early) -- the
    # kernel's early tail at 8 mV was 300x lighter than the independent
    # picture's and its late tail heavier. One step appends a symbol
    # (either level, equally) and casts the edge's vote at the phase the
    # mass is at: the class's own probabilities, from the sign tables.
    # The fixed point is the stationary joint of (class, phase), i.e. every
    # class's conditional phase density -- not the Boltzmann density of the
    # mean curve shifted by a class bias, which was right to 0.2 samples in
    # the mean but 2-3.6x light beyond 8.5 samples for the classes that err
    # (ROADMAP P3 #14). Reproduced in Monte Carlo against the kernel's own
    # record with its loop's integral path and the transmitted pattern in:
    # P(phase > 8.5 samples) 3.75e-5 against 3.70e-5 at 8 mV + 0.019 UI.
    # Not in the chain: the integral path (its state would double the
    # dimension; it accounts for the marginal's tail, which p0 carries)
    # and the pattern's own correlations (PRBS31's x_k = x_(k-28) + x_(k-31)
    # recurs the run structure at the loop's memory, 7x the independent
    # data's tail at 8 mV; PRBS13 0.1x) -- the class mixture is scaled onto
    # p0 so only the classes' relative shapes come from here.
    # The step i -> i+1 re-expresses the window relative to the next
    # symbol: h'_1 = n, h'_q = h_(q-1) xor n, n' = the new one, h_12 is
    # dropped. Class index bits: h_1 .. h_12 at 0 .. n_hist-1, n at n_hist.
    # The two predecessors of a class differ only in h_12, and where n is
    # set the history is complemented -- which on the low bits is the
    # index read backwards -- so the arrival is a sum over h_12 and one
    # reversed slice, no gather. "The two symbols before i agree" is
    # bit 0 == bit 1, so the routing below works on quadrant views.
    half = n_cls // 4                       # 2^(n_hist - 1): the bits h_1 .. h_(n_hist-1)
    n_u = us.size
    n_q = n_cls // 4
    t_old = hist[:, 1]                                                    # symbol i-2, relative to i
    probs = []
    for b in (0, 1):
        s_old = (t_old * (1 - 2 * b)).astype(np.float32)[:, None]
        p_stay = 0.5 * (1.0 + s_old * a_new)
        p_vote = 1.0 - p_stay
        p_late = p_vote * 0.5 * (1.0 + s_old * c_e)
        probs.append((p_stay.astype(np.float32), p_late.astype(np.float32), (p_vote - p_late).astype(np.float32)))
    n_mv = n_sub if kp > 0.0 else 0                 # bins a vote moves the mass (none: nothing moves)
    n_state = 4 if ki > 0.0 else 2
    buf = [np.zeros((n_state, n_cls, n_u), dtype=np.float32) for _ in range(2)]
    arr = [np.empty((n_cls, n_u), dtype=np.float32) for _ in range(2)]
    tmp = [np.empty((n_cls, n_u), dtype=np.float32) for _ in range(4)]

    def arrive(x: np.ndarray, out_a: np.ndarray) -> None:
        """Half the mass of each class's two predecessors, into ``out_a``."""
        summed = x.reshape(2, 2, half, n_u).sum(axis=1)                  # (n, h_12 summed, h_1..h_11)
        a4 = out_a.reshape(2, half, 2, n_u)                               # (new, h'_2..h'_12, h'_1 = n)
        np.multiply(summed[0], 0.5, out=a4[0, :, 0])
        np.multiply(summed[1, ::-1], 0.5, out=a4[0, :, 1])
        a4[1] = a4[0]

    def quads(x: np.ndarray):
        """(same, diff) quadrant views: bit 1 == bit 0, and not."""
        v = x.reshape(n_q, 2, 2, n_u)
        return (v[:, 0, 0], v[:, 1, 1]), (v[:, 0, 1], v[:, 1, 0])

    def tables_at(k_tab, w_tab, tabs=None):
        """The vote tables ``k_tab + w_tab`` bins along the grid, linear
        between two bins and held at the ends (the kernel's arithmetic)."""
        i0 = np.clip(np.arange(n_u) + k_tab, 0, n_u - 1)
        i1 = np.clip(np.arange(n_u) + k_tab + 1, 0, n_u - 1)
        w1 = np.float32(w_tab)
        w0 = np.float32(1.0) - w1
        return [tuple(t[:, i0] * w0 + t[:, i1] * w1 for t in pb) for pb in (probs if tabs is None else tabs)]

    def transport(st, out, probs_n, integ):
        """The votes' part of a symbol, added into ``out``: ``st`` = mass
        for the two pairing states, then (``integ``) the same masses times
        the integrator's mean."""
        stay, late, early, extra = tmp
        for b in (0, 1):
            p_stay, p_late, p_early = probs_n[b]
            for i_j, j in enumerate((b, b + 2) if integ else (b,)):
                arrived = arr[i_j]
                arrive(st[j], arrived)
                # staying keeps the raw sign: right iff the two symbols
                # agree; a vote flips it: right iff they differ
                k_same, k_diff = (b, 1 - b) if j < 2 else (b + 2, 3 - b)
                np.multiply(arrived, p_stay, out=stay)
                np.multiply(arrived, p_late, out=late)
                np.multiply(arrived, p_early, out=early)
                if j >= 2:
                    # the vote's own step into the integrator
                    np.multiply(arr[0], p_late, out=extra)
                    extra *= ki
                    late += extra
                    np.multiply(arr[0], p_early, out=extra)
                    extra *= ki
                    early -= extra
                st_same, st_diff = quads(stay)
                la_same, la_diff = quads(late)
                ea_same, ea_diff = quads(early)
                to_same_s, to_same_d = quads(out[k_same])
                to_diff_s, to_diff_d = quads(out[k_diff])
                for dst, src in zip(to_same_s, st_same):
                    dst += src
                for dst, src in zip(to_diff_d, st_diff):
                    dst += src
                for dst, src in zip(to_diff_s, la_same):
                    dst[:, n_mv:] += src[:, :n_u - n_mv]
                for dst, src in zip(to_same_d, la_diff):
                    dst[:, n_mv:] += src[:, :n_u - n_mv]
                for dst, src in zip(to_diff_s, ea_same):
                    dst[:, :n_u - n_mv] += src[:, n_mv:]
                for dst, src in zip(to_same_d, ea_diff):
                    dst[:, :n_u - n_mv] += src[:, n_mv:]

    def push(out, i_mean):
        """The integrator's push on every array of ``out``, at its mean
        given the phase (over the classes: it remembers further back than
        the window), as a chance of one bin in its direction."""
        frac = np.clip(np.abs(i_mean) / dus, 0.0, 1.0)
        f_up = np.where(i_mean > 0.0, frac, 0.0).astype(np.float32)[None, :]
        f_down = np.where(i_mean < 0.0, frac, 0.0).astype(np.float32)[None, :]
        f_up[0, -1] = 0.0
        f_down[0, 0] = 0.0
        up, down, side = tmp[0], tmp[1], tmp[2]
        if second_order:
            # Lax-Wendroff fluxes: the first-order (upwind) move of a
            # fraction c of a bin's mass one bin on adds c (1 - c) / 2
            # bins^2 of diffusion a step, which the tails read as a
            # wider loop (the factor fell 1.71 / 1.32 / 1.17 at 8 mV as
            # the grid went 0.5 / 0.25 / 0.125 samples); the second-order
            # flux takes it back. Outward of the mode the density falls
            # in the push's direction, so the flux stays within (0, c m]
            # and no mass goes negative. Flux = m (c - g) + g m_next.
            g_up = (0.5 * f_up * (1.0 - f_up)).astype(np.float32)
            g_down = (0.5 * f_down * (1.0 - f_down)).astype(np.float32)
            a_up, a_down = f_up - g_up, f_down - g_down
        else:
            a_up, a_down = f_up, f_down
        # each push is non-zero on one side of the grid only
        cols_up = np.flatnonzero(f_up[0] > 0.0)
        cols_dn = np.flatnonzero(f_down[0] > 0.0)
        up_lo, up_hi = (int(cols_up[0]), int(cols_up[-1]) + 1) if cols_up.size else (0, 0)
        dn_lo, dn_hi = (int(cols_dn[0]), int(cols_dn[-1]) + 1) if cols_dn.size else (1, 1)
        for o in out:
            # both fluxes from the mass before either moves (f_up[-1] = 0,
            # f_down[0] = 0 keep the neighbours on the grid)
            f_u = up[:, up_lo:up_hi]
            np.multiply(o[:, up_lo:up_hi], a_up[:, up_lo:up_hi], out=f_u)
            f_d = down[:, dn_lo:dn_hi]
            np.multiply(o[:, dn_lo:dn_hi], a_down[:, dn_lo:dn_hi], out=f_d)
            if second_order:
                np.multiply(o[:, up_lo + 1:up_hi + 1], g_up[:, up_lo:up_hi], out=side[:, up_lo:up_hi])
                f_u += side[:, up_lo:up_hi]
                np.multiply(o[:, dn_lo - 1:dn_hi - 1], g_down[:, dn_lo:dn_hi], out=side[:, dn_lo:dn_hi])
                f_d += side[:, dn_lo:dn_hi]
            o[:, up_lo:up_hi] -= f_u
            o[:, dn_lo:dn_hi] -= f_d
            o[:, up_lo + 1:up_hi + 1] += f_u
            o[:, dn_lo - 1:dn_hi - 1] += f_d

    # the integrator's mean by phase at the last numpy step (the far
    # history's fields ride the same push, below)
    i_last = [None]

    # (k_tab, w_tab: no annotations, and not the names of this function's
    # own locals -- compiled for the Android build an annotated ``frac:
    # float`` became a C double that the integrator's ``frac`` array
    # could not be assigned to)
    def advance(st, out, k_tab=0, w_tab=0.0, n_field=0):
        """One symbol. ``st`` = mass for the two pairing states, then (with
        the integral path) the same masses times the integrator's mean,
        then ``n_field`` pairs carried as the mass is;
        ``k_tab + w_tab`` bins: where the vote tables are read from."""
        for o in out:
            o.fill(0.0)
        probs_n = probs if k_tab == 0 and w_tab == 0.0 else tables_at(k_tab, w_tab)
        transport(st, out, probs_n, n_state == 4)
        for i_f in range(n_field):
            lo_f = n_state + 2 * i_f
            transport(st[lo_f:lo_f + 2], out[lo_f:lo_f + 2], probs_n, False)
        if n_state == 4:
            m_tot = out[0].sum(axis=0) + out[1].sum(axis=0)
            i_mean = (out[2].sum(axis=0) + out[3].sum(axis=0)) / np.maximum(m_tot, 1e-30)
            i_last[0] = i_mean
            if _PATTERN_PHASE_TRACE is not None:
                _PATTERN_PHASE_TRACE["i_mean"] = i_mean.copy()
            push(out, i_mean)

    advance_np = advance

    # --- the votes see the symbols beyond the window ---
    # The sign tables take the ISI from beyond the window as noise drawn
    # afresh at every sample. It is not: the same symbols, a cursor on, and
    # a vote goes the way they push its two samples. For a Gaussian part X
    # of a sample, Cov(X, branch) = var(X) d P(branch) / d(the sample's
    # mean) (Stein) -- symbol by symbol, its cursor at the vote's sample
    # times the table's slope there. That is a source into the far
    # history's fields (below), beside what the class says of the symbol
    # leaving: the mass through the tables' slopes, times the cursor m
    # symbols beyond the window at the data sample and at the edge sample,
    # into the field m + 1 symbols beyond the window as it then stands.
    # First order: the votes that follow read their tables as before, not
    # given the field -- the same far symbols lean on several votes running,
    # and where a tone holds the loop late (150 MHz, 0.1 UI, 3-12 mV) the
    # time engine's far ISI at 8-12 samples late is still about twice the
    # field's (-0.9 to -3.0 mV against -0.4 to -1.2, 294 errors at 3 mV).
    # With no tone at 8 mV + 0.019 UI the fields' mean where the errors are
    # is +0.83 mV with it, +0.94 without, the time engine's +0.84.
    src_tabs = None
    if _VOTES_SEE_FAR and _FAR_HISTORY and n_hist >= 2 and n_post > n_hist:
        d_a = sign_table(x_new, xt_d, True)
        d_c = sign_table(x_new - osr / 2.0, xt_e, True)
        m_v = np.arange(0, n_post - n_hist)
        cv_d = swing * at_e(x_new[None, :] + ((1 + n_hist + m_v) * osr)[:, None])          # (lag, phase)
        cv_e = swing * at_e(x_new[None, :] - osr / 2.0 + ((1 + n_hist + m_v) * osr)[:, None])
        h_o = hist[:, n_hist - 2].astype(np.float32)[:, None]   # the oldest symbol once the window has moved on
        tabs_d, tabs_e = [], []

        def no_dust(t):
            """A slope table in float32 with what is under 1e-20 of a vote
            set to nothing: where a vote is certain the slope runs down
            through float32's subnormals (4 % of a table at 3 mV), and
            arithmetic on those is several times slower -- the source's
            kernel call took 4.3 ms with them, 1.1 without (2026-12-27).
            The largest entries are 0.5; the source moves by 1e-20 of itself."""
            t = t.astype(np.float32)
            t[np.abs(t) < 1e-20] = 0.0
            return t

        for b in (0, 1):
            s_old = (t_old * (1 - 2 * b)).astype(np.float32)[:, None]
            dd_stay = 0.5 * s_old * d_a * h_o
            dd_late = -dd_stay * 0.5 * (1.0 + s_old * c_e)
            p_vote_b = 1.0 - probs[b][0]
            de_late = p_vote_b * 0.5 * s_old * d_c * h_o
            tabs_d.append(tuple(no_dust(t) for t in (dd_stay, dd_late, -dd_stay - dd_late)))
            tabs_e.append((np.zeros_like(de_late, dtype=np.float32), no_dust(de_late), no_dust(-de_late)))
        src_tabs = (tabs_d, tabs_e, cv_d, cv_e)

    buf[0][0][...] = (p0 / n_cls).astype(np.float32)[None, :]
    cur, nxt_buf = buf
    sig = p0 > 1e-6 * p0.max()
    mean0 = float(np.sum(p0 * us) * dus)
    rms0 = float(np.sqrt(max(float(np.sum(p0 * (us - mean0) ** 2) * dus), 1e-12)))
    p_s = p0
    n_used = 0
    done = False
    # the step: the numpy one above defines it; the fused loop
    # (cdr/pattern_chain.py, numba) gives its arrays bit for bit, 4-5x faster
    if kernel == "auto":
        from ..cdr.pattern_chain import chain_step as kernel
        if _PATTERN_PHASE_TRACE is not None:
            kernel = None           # the trace reads the integrator's mean from the numpy step
    elif kernel == "numpy":
        kernel = None
    if kernel is not None:
        p_st = np.ascontiguousarray(np.stack([probs[0][0], probs[1][0]]))
        p_la = np.ascontiguousarray(np.stack([probs[0][1], probs[1][1]]))
        p_ea = np.ascontiguousarray(np.stack([probs[0][2], probs[1][2]]))

        def advance(st, out, k_tab=0, w_tab=0.0, n_field=0):    # noqa: F811 -- the same step, fused
            kernel(st, out, p_st, p_la, p_ea, n_hist, n_mv, float(ki), bool(second_order),
                   float(dus), int(k_tab), float(w_tab), int(n_field))
    pc_tone = None
    far_mean_tone = None
    psi_w = None
    if tone is not None and tone[0] > 0.0 and tone[1] > 0.0:
        # --- a sinusoidal jitter tone: the chain driven over the tone's period ---
        # The data's edges sit theta_n = A sin(2 pi f n) from where they
        # would be, and everything the chain reads -- the votes, the errors --
        # is a function of the sampling phase *relative to the data*. The mass
        # stays on the sampling phase (a vote moves whole bins); the vote
        # tables are read at phase - theta, and each symbol's mass is counted
        # at phase - theta for the read. The loop's following of the tone, the
        # integrator's share of it and what is left on the sampler are then
        # the chain's own, with the classes' correlation under the swing --
        # which a static push off the lock (0.89-0.99 for +-0.08 UI) or a
        # constant drift on the integrator's push (cancelled by its moment)
        # did not give (ROADMAP P2 #45). The frequency is taken as q cycles
        # in p whole symbols (within 0.5 %), so the driven chain is periodic
        # and its fixed point is a cycle: windows of p symbols until the
        # window's mean density repeats.
        amp = float(tone[0])
        p_sym, q_cyc = _tone_period(float(tone[1]))
        theta = amp * np.sin(2.0 * np.pi * q_cyc * np.arange(p_sym + 1) / p_sym)   # the data edges [samples]
        # the cycle is read at 32 symbols of each of its periods, evenly
        # (the engine's own arcsine takes 32 points), or at all it has
        n_read = min(p_sym, 32 * q_cyc)
        read_at = set(np.unique(np.rint(np.arange(n_read) * (p_sym / n_read)).astype(int)).tolist())
        acc = np.zeros((n_cls, n_u), dtype=np.float64)
        # the tone's phase where each symbol's mass is counted, in
        # ``n_psi`` bins round the cycle (the edges' own offsets, below)
        want_psi = bool(_EDGES_OWN_OFFSET)
        n_psi = 16
        acc_psi = np.zeros((n_psi, n_cls, n_u), dtype=np.float32) if want_psi else None
        psi_sc = np.zeros((n_psi, 3))                # per bin: sum of sin, of cos, the reads in it
        psi_w = None
        prev_mix = None
        # the far history's fields (below) start from nothing and forget at
        # their slower decay: they are warmed for as long as that takes to
        # fall to ``_FAR_WARM``, ending where the cycle starts -- from the mass as it
        # stood that many symbols before, kept from the last window (whole
        # windows of warming, as until 2026-12-27, were 1600 steps of 8
        # arrays at 20 MHz where 950 do)
        far_on = bool(_FAR_HISTORY and _UNDER_A_TONE_TOO and n_hist >= 2 and n_dfe > 0 and far_fit is not None)
        k_far = int(np.ceil(np.log(_FAR_WARM) / np.log(max(far_fit[0])))) if far_on else 0
        i_far = (-k_far) % p_sym if far_on else -1
        far_from = np.zeros_like(cur) if far_on else None
        for _w in range(max(int(tone_windows), 2)):
            acc.fill(0.0)
            if want_psi:
                acc_psi.fill(0.0)
            for i_n in range(p_sym):
                if i_n == i_far:
                    np.copyto(far_from, cur)
                # the votes were cast on symbol n's samples: the tables at phase - theta_n
                x_v = -theta[i_n] / dus
                k_v = int(np.floor(x_v))
                advance(cur, nxt_buf, k_v, x_v - k_v)
                cur, nxt_buf = nxt_buf, cur
                if i_n not in read_at:
                    continue
                tot = float(cur[0].sum() + cur[1].sum())
                for o in cur:
                    o /= tot
                # symbol n + 1's mass, counted at its phase relative to the data
                x_r = -theta[i_n + 1] / dus
                k_r = int(np.floor(x_r))
                w_r = x_r - k_r
                m_n = cur[0] + cur[1]
                f_psi = (q_cyc * (i_n + 1) / p_sym) % 1.0
                k_psi = min(int(f_psi * n_psi), n_psi - 1)
                if _w == 0:
                    psi_sc[k_psi] += (np.sin(2.0 * np.pi * f_psi), np.cos(2.0 * np.pi * f_psi), 1.0)
                for k_b, w_b in ((k_r, 1.0 - w_r), (k_r + 1, w_r)):
                    if w_b <= 0.0 or abs(k_b) >= n_u:
                        continue                    # nothing, or all of it off the grid
                    dst = slice(k_b, None) if k_b >= 0 else slice(None, n_u + k_b)
                    src = slice(None, n_u - k_b) if k_b >= 0 else slice(-k_b, None)
                    acc[:, dst] += w_b * m_n[:, src]
                    if want_psi:
                        acc_psi[k_psi][:, dst] += np.float32(w_b) * m_n[:, src]
            n_used += p_sym
            acc /= len(read_at)
            mix = acc.sum(axis=0) / dus
            walk = abs(float(np.sum(mix * us) * dus) - mean0)
            # a swing that carries the mass off the grid (half a UI either
            # way) is a loop slipping, as a mean that walks off is
            if walk > rms0 or float(acc.sum()) < 1.0 - 1e-3:
                p_s = mix
                done = False
                break
            if prev_mix is not None:
                done = float(np.max(np.abs(mix[sig] / np.maximum(prev_mix[sig], 1e-300) - 1.0))) < tol
            prev_mix = mix
            p_s = mix
            pc_tone = acc.copy()
            if want_psi:
                tot_psi = acc_psi.sum(axis=0)
                # (no mass at a class and phase: any weights, they are not read)
                psi_w = np.where(tot_psi[None, :, :] > 0.0, acc_psi / np.maximum(tot_psi, 1e-37)[None, :, :],
                                 np.float32(1.0) * (psi_sc[:, 2] > 0.0)[:, None, None]
                                 / max(int(np.sum(psi_sc[:, 2] > 0.0)), 1)).astype(np.float32)
            if done:
                break
        n_steps = 0
        if far_on and done and pc_tone is not None:
            # --- the far history under the tone ---
            # The same fields as with no tone (below), carried round the
            # cycle with the mass: each step a field takes in what the
            # class says of the symbol leaving the window (times the mass)
            # and keeps ``rho`` of itself -- the cursors beyond the window
            # as a sum of two decays (``far_fit``), a field for each. A few
            # windows for them to settle, then one read as the mass is.
            rho_f, amp_f = far_fit
            n_f = len(rho_f)
            src_f = None
            if src_tabs is not None:
                # the votes' source (above) into each field: the cursors at
                # the vote's two samples summed over the lags with the
                # field's own decay
                src_f = []
                src_out = np.zeros((2, n_cls, n_u), dtype=np.float32)
                for i_f in range(n_f):
                    k_d = (src_tabs[2] * (rho_f[i_f] ** (1 + np.arange(src_tabs[2].shape[0])))[:, None]).sum(axis=0).astype(np.float32)[None, :]
                    k_e = (src_tabs[3] * (rho_f[i_f] ** (1 + np.arange(src_tabs[3].shape[0])))[:, None]).sum(axis=0).astype(np.float32)[None, :]
                    tb = [tuple((td_ * k_d + te_ * k_e).astype(np.float32) for td_, te_ in zip(src_tabs[0][b], src_tabs[1][b]))
                          for b in (0, 1)]
                    if kernel is not None:
                        tb = tuple(np.ascontiguousarray(np.stack([tb[0][q], tb[1][q]])) for q in range(3))
                    src_f.append(tb)
            g_old = (hist[:, n_hist - 2] * hist[:, n_hist - 1]).astype(np.float32)[:, None]
            big = [np.zeros((n_state + 2 * n_f, n_cls, n_u), dtype=np.float32) for _ in range(2)]
            big[0][:n_state] = far_from
            f_cur, f_nxt = big
            acc_m = np.zeros((n_cls, n_u), dtype=np.float64)
            acc_x = np.zeros((n_f, n_cls, n_u), dtype=np.float64)
            for i_far_step in range(k_far + p_sym):
                i_n = (i_far + i_far_step) % p_sym
                for i_f in range(n_f):
                    for b_f in (0, 1):
                        fld = f_cur[n_state + 2 * i_f + b_f]
                        fld *= np.float32(rho_f[i_f])
                        fld += f_cur[b_f]
                        fld *= g_old
                x_v = -theta[i_n] / dus
                k_v = int(np.floor(x_v))
                advance(f_cur, f_nxt, k_v, x_v - k_v, n_f)
                if src_f is not None:
                    for i_f in range(n_f):
                        if kernel is not None:
                            kernel(np.ascontiguousarray(f_cur[:2]), src_out, src_f[i_f][0], src_f[i_f][1], src_f[i_f][2],
                                   n_hist, n_mv, 0.0, bool(second_order), float(dus), int(k_v), float(x_v - k_v), 0)
                        else:
                            src_out.fill(0.0)
                            transport(f_cur[:2], src_out, tables_at(k_v, x_v - k_v, src_f[i_f]), False)
                        f_nxt[n_state + 2 * i_f] += src_out[0]
                        f_nxt[n_state + 2 * i_f + 1] += src_out[1]
                f_cur, f_nxt = f_nxt, f_cur
                if i_n not in read_at:
                    continue
                tot = float(f_cur[0].sum() + f_cur[1].sum())
                for o in f_cur:
                    o /= tot
                if i_far_step < k_far:
                    continue
                x_r = -theta[i_n + 1] / dus
                k_r = int(np.floor(x_r))
                w_r = x_r - k_r
                parts = [f_cur[0] + f_cur[1]] + [f_cur[n_state + 2 * i_f] + f_cur[n_state + 2 * i_f + 1]
                                                 for i_f in range(n_f)]
                for k_b, w_b in ((k_r, 1.0 - w_r), (k_r + 1, w_r)):
                    if w_b <= 0.0 or abs(k_b) >= n_u:
                        continue
                    dst = slice(k_b, None) if k_b >= 0 else slice(None, n_u + k_b)
                    src = slice(None, n_u - k_b) if k_b >= 0 else slice(-k_b, None)
                    acc_m[:, dst] += w_b * parts[0][:, src]
                    for i_f in range(n_f):
                        acc_x[i_f][:, dst] += w_b * parts[1 + i_f][:, src]
            n_used += k_far + p_sym
            x_sum = np.sum(amp_f[:, None, :] * acc_x, axis=0)
            far_mean_tone = hist[:, n_hist - 1][:, None] * x_sum / np.maximum(acc_m, 1e-300)
            far_mean_tone[acc_m <= 0.0] = 0.0
    for _ in range(n_steps):
        n_used += 1
        advance(cur, nxt_buf)
        cur, nxt_buf = nxt_buf, cur
        tot = float(cur[0].sum() + cur[1].sum())
        for o in cur:
            o /= tot
        mix = (cur[0].sum(axis=0) + cur[1].sum(axis=0)).astype(np.float64) / dus
        # a loop whose mean walks off by its own RMS is slipping (a closed
        # eye: NRZ 32G static, no noise, BER 0.1 -- 600 steps for nothing);
        # no stationary picture holds
        walk = abs(float(np.sum(mix * us) * dus) - mean0)
        if walk > rms0:
            p_s = mix
            break
        # converged where the engine's density has mass, tail included,
        # relative to itself: the tails converge last and set the factor
        done = float(np.max(np.abs(mix[sig] / np.maximum(p_s[sig], 1e-300) - 1.0))) < tol
        p_s = mix
        if done:
            break
    mass = cur[:2]
    pc = (mass[0] + mass[1]).astype(np.float64) if pc_tone is None else pc_tone
    own_dfe = tone is not None or _JOINT_DFE_WITHOUT_A_TONE
    # --- the symbols beyond the window, given the class and the phase ---
    # The phase remembers further back than the window: the votes that took
    # it late were cast on edges that have since left the classes' history,
    # and where it is late those symbols are not as likely either way. The
    # chain holds that: the mass times the product of the window's oldest
    # symbol and the one m further back is the mass's own field carried m
    # symbols on, each step times the two oldest symbols' product (what the
    # class says of the symbol leaving) -- exact for the chain, whose votes
    # see the class and the phase. Their cursors' sum is each class's mean
    # ISI from beyond the window at each phase, which the read took as zero.
    far_mean = None
    want_far = (own_dfe and pc_tone is None) or _PATTERN_PHASE_TRACE is not None
    if _FAR_HISTORY and done and want_far and pc_tone is None and n_hist >= 2 and n_dfe > 0:
        n_lag = min(int(_FAR_HISTORY_LAGS), c_far.shape[0])
        advance_np(cur, nxt_buf)                     # the fixed point's own push and loss (cur is kept)
        tot = float(nxt_buf[0].sum() + nxt_buf[1].sum())
        i_fix = i_last[0] if n_state == 4 else None
        g_old = (hist[:, n_hist - 2] * hist[:, n_hist - 1]).astype(np.float32)[:, None]
        y_a = [cur[0].copy(), cur[1].copy()]
        y_b = [nxt_buf[0], nxt_buf[1]]
        x_acc = np.zeros((n_cls, n_u), dtype=np.float64)
        lag_tr = []
        for i_lag in range(n_lag):
            for o_y in y_a:
                o_y *= g_old
            for o_y in y_b:
                o_y.fill(0.0)
            transport(y_a, y_b, probs, False)
            if src_tabs is not None and 1 <= i_lag <= src_tabs[2].shape[0]:
                for tabs_v, cv in ((src_tabs[0], src_tabs[2]), (src_tabs[1], src_tabs[3])):
                    cvm = cv[i_lag - 1].astype(np.float32)[None, :]
                    transport([cur[0] * cvm, cur[1] * cvm], y_b, tabs_v, False)
            if i_fix is not None:
                push(y_b, i_fix)
            for o_y in y_b:
                o_y /= tot
            field = (y_b[0] + y_b[1]).astype(np.float64)
            x_acc += field * c_far[i_lag][None, :]
            if _PATTERN_PHASE_TRACE is not None:
                lag_tr.append(field * hist[:, n_hist - 1][:, None])
            y_a, y_b = y_b, y_a
        m_sum = (cur[0] + cur[1]).astype(np.float64)
        far_mean = hist[:, n_hist - 1][:, None] * x_acc / np.maximum(m_sum, 1e-300)
        far_mean[m_sum <= 0.0] = 0.0
        if _PATTERN_PHASE_TRACE is not None:
            _PATTERN_PHASE_TRACE.update(far_mean=far_mean.copy(), far_lags=lag_tr)
    if _PATTERN_PHASE_TRACE is not None and far_mean_tone is not None:
        _PATTERN_PHASE_TRACE.update(far_mean=far_mean_tone.copy())
    if _PATTERN_PHASE_TRACE is not None:
        _PATTERN_PHASE_TRACE.update(far_fit=far_fit, c_far=c_far)
    marginal_error = float(np.max(np.abs(p_s[sig] / p0[sig] - 1.0))) if sig.any() else 0.0
    if _PATTERN_PHASE_TRACE is not None:
        _PATTERN_PHASE_TRACE.update(us=us, p0=p0, p_s=p_s, p_err=p_err, pc_raw=pc.copy(), n_steps=n_used,
                                    mass_state=[m_b.copy() for m_b in mass],
                                    hist=hist, nxt=nxt, margin=margin, var_rest=var_rest, c_post=c_post,
                                    c0=at(pos), c_pre=at(pos - osr), lock=lock, swing=swing, peak=peak)
    if onto_p0 is None:
        # with the integral path the chain's own marginal is the loop's
        # phase on random data; without it only its class posterior is
        onto_p0 = not ki > 0.0
    if onto_p0:
        # the class posterior P(class | phase) from the chain, on the
        # engine's marginal. It is the chain's only where the chain itself
        # puts a fair share of p0's mass (``trust``): the tails beyond come
        # from paths it does not have (the integral path, the pattern's
        # correlations), and read there it extrapolates -- on the NRZ 28G
        # analytic preset its own marginal is 1e-17 of p0 at the phases
        # its errors sit and the factor read 2e-6. Outward of the last
        # phase the share is still ``trust`` on either side the posterior
        # stays the one there. Checked to 10 samples late on the NRZ 16G
        # preset at 8 mV (the class with the errors 0.86-1.4x the kernel's
        # there, where the chain carries 1e-3 of p0).
        rel = p_s / np.maximum(p0, 1e-300)
        posterior = pc / np.maximum(p_s * dus, 1e-300)[None, :]
        i_mode = int(np.argmax(p0))
        ok = rel >= trust
        hi = i_mode
        while hi + 1 < us.size and ok[hi + 1]:
            hi += 1
        lo = i_mode
        while lo - 1 >= 0 and ok[lo - 1]:
            lo -= 1
        if ok[i_mode]:
            posterior[:, hi + 1:] = posterior[:, hi:hi + 1]
            posterior[:, :lo] = posterior[:, lo:lo + 1]
        else:
            posterior[...] = 1.0 / n_cls
        pc = posterior * (p0 * dus)[None, :]
    pc /= np.maximum(pc.sum(axis=1, keepdims=True) * dus, 1e-300)
    shift = (pc * us[None, :]).sum(axis=1) * dus
    # --- what the joint is read through: the DFE where it settles on that joint ---
    # The engine's read (and ``read_indep`` below, its stand-in) holds the
    # taps at the lock's cursors and passes a wrong decision on through tap
    # 1 whatever the class. A sign-sign DFE settles off them once the phase
    # moves, and the errors sit where the next symbol errs after them
    # every other time: both are the joint read's own -- under a tone; with
    # none the taps are solved and reported, the read left as it was
    # (``_JOINT_DFE_WITHOUT_A_TONE``).
    p_num = p_err
    taps_set = None
    if m_d and done and dfe_adapts and _SETTLE_DFE and dfe_taps is None:
        t_try, ok = settle_taps(pc * dus)
        if ok:
            taps_set = t_try
    far_use = (far_mean if pc_tone is None else far_mean_tone) if own_dfe else None
    # --- under a tone, every edge at its own offset ---
    # The chain moves a symbol and all its neighbours by the one offset
    # theta_n of the edge that starts it. The edge that ends it sits at
    # theta_(n+1), the one j symbols back at theta_(n-j): a transition there
    # moves the sample by the step response's slope times the difference.
    # theta_m - theta_n = A (sin psi (cos w j - 1) + cos psi sin w j) for the
    # edge j symbols on, psi the tone's phase at the sampled symbol -- so the
    # margin moves by A (U sin psi + V cos psi) with U, V sums over the
    # window's edges (the symbol past each end of it either way, at its
    # mean), nearly all of it the sampled symbol's own trailing edge. Where
    # the loop is late psi is not uniform: it lags the tone, late where the
    # data is moving early, and then the edge ahead -- the one the late
    # sample is close to -- is earlier still. The mass is counted by psi in
    # ``n_psi`` bins as the cycle is read, and the read takes each class's
    # margin as that mixture about its mean (above the loop the mean is
    # small and the spread is the whole of it). Nothing as the tone goes to
    # nothing. Against the time engine's samples rebuilt with every edge at
    # its own offset, weighted by the errors at 7-11 samples late, 0.1 UI:
    # 150 MHz -0.72 / -0.69 / -0.63 / -0.55 mV here, -0.72 / -0.73 / -0.59 /
    # -0.57 measured; 600 MHz +0.21 / +0.17 / +0.13, +0.23 / +0.20 / +0.06;
    # 1 GHz +1.17 / +0.98, +1.08 / +1.06 (40 seeds of 1M each, 2026-12-27).
    edge_shift = edge_mix = None
    if psi_w is not None and pc_tone is not None and done:
        w_t = 2.0 * np.pi * q_cyc / p_sym
        u_e = np.zeros((n_cls, n_u))
        v_e = np.zeros((n_cls, n_u))

        def add_edge(j_on, coef):
            u_e[...] += coef * (np.cos(w_t * j_on) - 1.0)
            v_e[...] += coef * np.sin(w_t * j_on)

        # the edge ahead (a transition if the next symbol differs) and the
        # one after it (the symbol beyond is either, equally)
        add_edge(1, -swing * (nxt[:, None] - 1.0) * slope(pos - osr)[None, :])
        add_edge(2, swing * nxt[:, None] * slope(pos - 2 * osr)[None, :])
        for j_b in range(1, n_hist):
            add_edge(-j_b, -swing * (hist[:, j_b - 1] - hist[:, j_b])[:, None] * slope(pos + j_b * osr)[None, :])
        add_edge(-n_hist, -swing * hist[:, n_hist - 1][:, None] * slope(pos + n_hist * osr)[None, :])
        used = psi_sc[:, 2] > 0.0
        sin_k = psi_sc[used, 0] / psi_sc[used, 2]
        cos_k = psi_sc[used, 1] / psi_sc[used, 2]
        w_k = psi_w[used]
        d_k = (amp * (sin_k[:, None, None] * u_e[None, :, :] + cos_k[:, None, None] * v_e[None, :, :])).astype(np.float32)
        edge_shift = np.sum(w_k * d_k, axis=0, dtype=np.float64)
        edge_mix = (w_k, d_k - edge_shift[None, :, :].astype(np.float32))
        if _PATTERN_PHASE_TRACE is not None:
            _PATTERN_PHASE_TRACE.update(edge_shift=edge_shift,
                                        edge_sd=np.sqrt(np.sum(w_k * edge_mix[1] ** 2, axis=0, dtype=np.float64)))
    if m_d and done and own_dfe and (_FOLLOW_ERRORS or taps_set is not None or far_use is not None
                                     or edge_shift is not None):
        t_num = taps if taps_set is None else taps_set
        shift_use = far_use
        if edge_shift is not None:
            shift_use = edge_shift if far_use is None else far_use + edge_shift
        pe_n, pw_n = error_table(t_num, _FOLLOW_ERRORS, shift_use, edge_mix)
        p_num, ep_n = with_propagation(pe_n, pw_n, _FOLLOW_ERRORS)
        if _PATTERN_PHASE_TRACE is not None:
            _PATTERN_PHASE_TRACE.update(p_num=p_num, p_num_raw=pe_n, ep_num=ep_n, taps_set=taps_set)
    read_joint = w_cls * float(np.sum(pc * p_num)) * dus
    read_indep = w_cls * float(np.sum(p0[None, :] * p_err)) * dus
    raw = read_joint / read_indep if read_indep > 0.0 else 1.0
    # the chain's marginal alone, no correlation: what a lane reads on a
    # clock whose phase is distributed as this loop's but which its own
    # data does not vote (another lane's loop, engine.shared_clock)
    read_marg = w_cls * float(np.sum(np.asarray(p_s, dtype=np.float64)[None, :] * p_err)) * dus
    raw_marg = read_marg / read_indep if read_indep > 0.0 and not onto_p0 else 1.0
    # The factor carries the chain's own marginal as well as the classes'
    # correlation, and below 1 it is the marginal: the engine's stationary
    # density is a Boltzmann fit to the linearised RMS whose tails run far
    # heavier than the loop's at low noise (NRZ 16G 6 mV: the kernel 0.74x
    # the read before the factor, the chain 0.80; NRZ 28G analytic at its
    # 4 mV preset: the kernel's phase never beyond 2 samples in 1.6e7
    # symbols, p0 1.1e-4 there, the chain 1e-5). Until 2026-10-26 it was
    # floored at 1. A chain that does not converge (a slipping loop) carries
    # no reading
    factor = raw if done else 1.0
    result = PatternPhase(factor=float(factor), shift=shift, history=hist.astype(np.int8),
                          next_same=nxt > 0, read_joint=float(read_joint), read_indep=float(read_indep),
                          phase_grid=us, cond_density=pc.astype(np.float32), marginal_error=marginal_error,
                          density=p_s, factor_raw=float(raw), steps=n_used, converged=bool(done),
                          factor_marginal=float(raw_marg if done else 1.0),
                          dfe_taps=None if taps_set is None else swing * taps_set)
    if key is not None:
        _PATTERN_PHASE_CACHE[key] = result
        while len(_PATTERN_PHASE_CACHE) > _PATTERN_PHASE_CACHE_SIZE:
            _PATTERN_PHASE_CACHE.popitem(last=False)
    return result
