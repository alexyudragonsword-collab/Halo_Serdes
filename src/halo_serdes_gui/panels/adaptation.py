"""Adaptation tab — DFE tap trajectories + convergence learning curve, or
the converged taps where the run kept no trajectory."""

from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import html

from .. import figures
from ..runner import RunRecord
from . import common

TITLE = "Adaptation"
TAB_ID = "adapt"


def render(rec: RunRecord):
    """DFE tap trajectories and their convergence; needs a time run."""
    if rec is None:
        return common.need_run_message()
    if not rec.ok:
        return common.error_block(rec)
    if rec.sim is None:
        return common.need_run_message()
    e = rec.sim.extras
    w_hist = e.get("w_dfe_hist")
    w_final = rec.sim.dfe_taps
    settle, train_end = e.get("settle", 0), e.get("train_end", 0)
    n_ave = e.get("n_ave", 1)
    if w_hist is None or len(w_hist) == 0:
        # No trajectory was kept: the ADC + DSP engine adapts its FFE and DFE
        # but records only where they ended. The view was two empty charts
        # saying "set dfe.adapt to lms/sign_sign" on a preset whose dfe.adapt
        # is lms (until 2026-12-30) -- show the converged taps instead.
        ffe = rec.sim.ffe_taps
        have = (ffe is not None and len(ffe) > 0) or (w_final is not None and len(w_final) > 0)
        if have:
            adapting = rec.cfg.rx.dfe.adapt != "none" or rec.cfg.rx.ffe.adapt != "none"
            return html.Div([
                common.graph(figures.taps_fig(ffe, w_final, ffe_pre=rec.cfg.rx.ffe.n_pre,
                                              title="Equaliser taps at the end of the run")),
                html.Div(("The taps where the run left them. This receiver keeps no tap "
                          "history, so there is no trajectory to draw"
                          + ("" if adapting else " (ffe.adapt and dfe.adapt are none: "
                                                 "these are the starting taps)")
                          + ". A tap at its limit (rx.dfe.tap_limits), or FFE weight "
                          "still large at the last pre- or postcursor, says the "
                          "equaliser is too short for this channel."),
                         style={"fontSize": "0.75rem", "color": "#5b6472"}),
            ])
    return html.Div([
        dbc.Row([
            dbc.Col(common.graph(figures.dfe_traj_fig(
                w_hist, w_final, settle, train_end, n_ave)), lg=7),
            dbc.Col(common.graph(figures.convergence_fig(
                w_hist, w_final, n_ave)), lg=5),
        ], className="g-2"),
        html.Div("Dotted lines mark converged tap values; shaded bands are the "
                 "CDR-settle and data-aided training windows. Enable DFE "
                 "adaptation (dfe.adapt = lms/sign_sign) to see it move.",
                 style={"fontSize": "0.75rem", "color": "#5b6472"}),
    ])
