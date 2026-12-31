"""What a first walk through the GUI as a user turned up (2026-12-30).

The task was "load a Touchstone channel, run, read the KP4 margin". Each test
here is one place where that walk got stuck or was told something wrong:

* the desktop's Touchstone field was a bare text box -- nothing listed the
  files the program ships, and nothing said a path was wrong until Run failed
  with scikit-rf's bare errno line;
* a file that ends below the link's Nyquist ran without a word: BER 0.48,
  "Loss @ Nyquist -inf dB" (the phone printed "NaN dB" and called the loss
  "extrapolated");
* a study the run's configuration cannot do offered its Run button, ran for
  seconds, then said so;
* guide-line labels on log axes sat at 10^value, on top of each other;
* every run of the PAM4 224G preset carried two raw scipy warnings from the
  jitter budget's tail fit (``tests/test_jitter.py`` has the fit itself).

The shared-layer checks need neither Dash nor a browser, so they run on the
phone's interpreter too.
"""

from __future__ import annotations

import json
import math

import pytest

pytest.importorskip("yaml")

from halo_serdes_app import api, runner, studies  # noqa: E402
from halo_serdes_app import config_bridge as cb  # noqa: E402

SHORT = "data/channels/peters_01_0605_T20_thru.s4p"          # ends at 15 GHz
LONG = "data/channels/TEC_Whisper42p8in_Meg6_THRU_C8C9.s4p"  # 40 GHz


def _values(preset="NRZ 28G analytic (COM/xtalk)", **over):
    vals = cb.config_to_values(cb.load_preset(preset))
    vals.update(over)
    return vals


def _touchstone(file, rate=None, **over):
    extra = {"channel.kind": "touchstone", "channel.file": file, **over}
    if rate is not None:
        extra["symbol_rate"] = rate
    return _values(**extra)


def _call(method, **payload):
    return json.loads(api.call(method, json.dumps(payload)))


# ---------------------------------------------------------- channel status ---

def test_channel_status_of_an_analytic_channel_is_silent():
    st = cb.channel_status(cb.build_config(_values()), read=True)
    assert st == {"ok": True, "message": "", "level": "", "note": ""}


def test_channel_status_names_a_missing_or_unset_file():
    unset = cb.channel_status(cb.build_config(_touchstone("")), read=True)
    assert not unset["ok"] and unset["message"] == "channel.file is unset"
    assert "bundled" in unset["note"]
    gone = cb.channel_status(cb.build_config(_touchstone("no_such.s4p")), read=True)
    assert not gone["ok"] and gone["level"] == "bad"
    assert gone["note"] == "file not found: no_such.s4p"


def test_channel_status_says_a_file_that_is_not_touchstone_cannot_be_read(tmp_path):
    junk = tmp_path / "junk.s4p"
    junk.write_text("not a touchstone file\n")
    st = cb.channel_status(cb.build_config(_touchstone(str(junk))), read=True)
    assert not st["ok"] and st["note"].startswith("cannot read this file")
    # without reading, a file that exists is all that is known
    assert cb.channel_status(cb.build_config(_touchstone(str(junk))))["ok"]


def test_channel_status_warns_when_the_file_ends_below_nyquist():
    """32 GBd on a file measured to 15 GHz: Nyquist is 16 GHz."""
    st = cb.channel_status(cb.build_config(_touchstone(SHORT, rate=32.0)), read=True)
    assert st["ok"] and st["level"] == "warn"
    assert "ends at 15.0 GHz" in st["note"] and "16.0 GHz" in st["note"]
    assert "passes nothing" in st["note"]
    assert st["short"].startswith("ends at 15.0 GHz")
    assert st["f_max_ghz"] == pytest.approx(15.0, rel=1e-6)


def test_channel_status_reports_band_and_loss_when_the_file_covers_nyquist():
    st = cb.channel_status(cb.build_config(_touchstone(LONG, rate=16.0)), read=True)
    assert st["ok"] and st["level"] == "ok"
    assert st["points"] == 4001 and st["f_max_ghz"] == pytest.approx(40.0, rel=1e-6)
    # the thru's own |Sdd21| at 8 GHz
    assert st["il_db_at_nyquist"] == pytest.approx(-18.7, abs=0.2)
    assert "dB at Nyquist (8.0 GHz)" in st["note"]


def test_derive_checks_the_file_without_opening_it(monkeypatch):
    """``derive`` runs on every edit: one ``stat``, never a read."""
    def boom(*_a, **_k):
        raise AssertionError("derive opened the channel file")
    monkeypatch.setattr(cb, "_touchstone_thru", boom)
    d = _call("derive", values=_touchstone(SHORT, rate=32.0))["data"]
    assert d["channel"] == {"ok": True, "message": ""}
    d = _call("derive", values=_touchstone("no_such.s4p"))["data"]
    assert d["channel"]["ok"] is False and "no_such.s4p" in d["channel"]["message"]


def test_import_touchstone_quotes_no_loss_beyond_the_file():
    """The phone's inspection: past the file's band the loss is null with a
    note that says why (it was -inf, null in JSON, "NaN dB" on screen)."""
    path = cb.resolve_data_file(SHORT)
    over = _call("import_touchstone", path=path, values=_values(symbol_rate=32.0))["data"]
    assert over["extrapolated"] is True and over["il_db_at_nyquist"] is None
    assert "passes nothing" in over["note"]
    inside = _call("import_touchstone", path=path, values=_values(symbol_rate=16.0))["data"]
    assert inside["extrapolated"] is False
    assert math.isfinite(inside["il_db_at_nyquist"]) and inside["il_db_at_nyquist"] < -20
    assert "dB at Nyquist" in inside["note"]


def test_the_phone_card_does_not_print_nan_for_that_loss():
    """The Kotlin side of the same thing, checked as text (the APK is built
    in CI, not here)."""
    from pathlib import Path

    kt = (Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/halo/"
          "serdes/probe/touchstone/TouchstoneCard.kt").read_text(encoding="utf-8")
    assert "ilDbAtNyquist.isNaN()" in kt and '"beyond the file"' in kt
    assert "extrapolated, not" not in kt.split("Text(")[-1]
    assert "passes nothing" in kt


# -------------------------------------------------------------------- runs ---

def test_a_run_on_a_short_file_carries_the_warning_first():
    rec = runner.run_from_values(_touchstone(SHORT, rate=32.0, **{"sim.n_symbols": 4000}),
                                 engines=("stat",))
    assert rec.ok, rec.error
    assert rec.warnings and rec.warnings[0].startswith("The channel file ends at 15.0 GHz")


def test_a_run_on_a_file_that_covers_nyquist_carries_no_such_warning():
    rec = runner.run_from_values(_touchstone(LONG, rate=16.0, **{"sim.n_symbols": 4000}),
                                 engines=("stat",))
    assert rec.ok, rec.error
    assert not any("channel file ends" in w for w in rec.warnings)


def test_a_missing_file_fails_with_the_field_and_the_folder():
    rec = runner.run_from_values(_touchstone("no_such.s4p"), engines=("stat",))
    assert not rec.ok
    assert "channel.file not found: 'no_such.s4p'" in rec.error
    assert "looked in" in rec.error


# ----------------------------------------------------------------- studies ---

def test_unsupported_says_what_a_configuration_cannot_run():
    analytic = cb.build_config(_values())
    file = cb.build_config(_touchstone(LONG, rate=16.0))
    adc = cb.build_config(cb.config_to_values(cb.load_preset("PAM4 224G ADC (106 GBd)")))
    optical = cb.build_config(cb.config_to_values(
        cb.load_preset("PAM4 100G/λ LPO (VCSEL + OM4)")))
    assert studies.unsupported("reach", analytic) is None
    assert "set channel.kind = analytic" in studies.unsupported("reach", file)
    assert "set channel.kind = analytic" in studies.unsupported("com", file)
    assert "needs an ADC run" in studies.unsupported("fixedpoint", analytic)
    assert studies.unsupported("fixedpoint", adc) is None
    assert "this link is electrical" in studies.unsupported("optical", analytic)
    assert studies.unsupported("optical", optical) is None
    assert studies.unsupported("tdecq", optical) is None
    assert "this link is electrical" in studies.unsupported("tdecq", analytic)
    for name in ("crosstalk", "multilane", "jtol", "jtol_stat", "seeds", "fec", ""):
        assert studies.unsupported(name, file) is None


def test_the_study_call_declines_before_running_an_engine(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("an engine ran for a study the config cannot do")
    monkeypatch.setattr(runner, "run_from_values", boom)
    d = _call("study", name="reach", values=_touchstone(LONG, rate=16.0))
    assert d["ok"], d
    assert "Touchstone file has no length" in d["data"]["note"]
    assert d["data"]["handle"] is None and d["data"]["plots"] == []


def test_the_study_functions_use_the_same_words():
    rec = runner.run_from_values(_touchstone(LONG, rate=16.0, **{"sim.n_symbols": 4000}),
                                 engines=("stat",))
    assert studies.reach_study(rec)["error"] == studies.unsupported("reach", rec.cfg)
    assert studies.com_study(rec)["error"] == studies.unsupported("com", rec.cfg)


# ----------------------------------------------------------------- desktop ---

@pytest.fixture(scope="module")
def gui():
    pytest.importorskip("dash")
    from halo_serdes_gui import app, config_form, figures

    return app, config_form, figures


def _text(node) -> str:
    """Every string in a Dash component tree."""
    if node is None:
        return ""
    if isinstance(node, (str, int, float)):
        return str(node)
    if isinstance(node, (list, tuple)):
        return " ".join(_text(n) for n in node)
    return _text(getattr(node, "children", None))


def test_the_touchstone_field_offers_the_bundled_files(gui):
    _app, form, _fig = gui
    ctl = form._control(cb.FIELD_BY_PATH["channel.file"], "")
    assert ctl.list == form.CHANNEL_LIST_ID
    offered = [o.value for o in form.channel_datalist().children]
    assert offered == [f"data/channels/{c['name']}" for c in cb.bundled_channels()]
    assert len(offered) >= 3
    # every offered spelling is one the config builder resolves
    for rel in offered:
        assert cb.channel_status(cb.build_config(_touchstone(rel, rate=10.0)))["ok"]
    # an ordinary text field is left alone
    assert getattr(form._control(cb.FIELD_BY_PATH["tx.fir_taps"], "1"), "list", None) is None


def test_the_note_under_the_touchstone_field(gui):
    _app, form, _fig = gui
    assert form.channel_note(_values()) is None                  # analytic
    gone = form.channel_note(_touchstone("no_such.s4p"))
    assert gone.children == "file not found: no_such.s4p"
    assert gone.className.endswith("cfg-note-bad")
    short = form.channel_note(_touchstone(SHORT, rate=32.0))
    assert short.className.endswith("cfg-note-warn")
    assert short.children.startswith("ends at 15.0 GHz")
    assert "Lower the symbol rate" in short.title               # the whole sentence
    ok = form.channel_note(_touchstone(LONG, rate=16.0))
    assert ok.className.endswith("cfg-note-ok") and "dB at Nyquist" in ok.children
    # a form that does not build yet says nothing rather than raise
    assert form.channel_note(_touchstone(LONG, **{"osr": "x"})) is None


def test_the_form_callback_puts_the_note_under_the_field(gui):
    app, _form, _fig = gui
    fns = {getattr(s.get("callback"), "__wrapped__", None).__name__: s["callback"].__wrapped__
           for s in app.build_app().callback_map.values()
           if getattr(s.get("callback"), "__wrapped__", None) is not None}
    values = _touchstone(SHORT, rate=32.0)
    ids = [{"type": "cfg", "path": p} for p in values]
    rows = [{"type": "cfg-row", "path": p} for p in values]
    classes, hints = fns["_ranges"](list(values.values()), ids, rows)
    at = {r["path"]: (c, h) for r, c, h in zip(rows, classes, hints)}
    assert at["channel.file"][0].endswith("mb-1")               # a note, not a bad row
    assert _text(at["channel.file"][1]).startswith("ends at 15.0 GHz")
    assert at["channel.kind"][1] == ""


def test_a_study_tab_says_why_it_cannot_run_before_it_is_run(gui):
    app, _form, _fig = gui
    rec = runner.run_from_values(_touchstone(LONG, rate=16.0, **{"sim.n_symbols": 4000}),
                                 engines=("stat",))
    panel = app._PANEL_BY_ID["sweeps"]
    gate = app._study_gate(panel, rec)
    assert "Not available for this run." in _text(gate)
    assert "set channel.kind = analytic" in _text(gate)
    button = gate.children[-1]
    assert button.id == "study-run" and button.disabled is True
    # a study the run can do keeps its button
    free = app._study_gate(app._PANEL_BY_ID["jtolstat"], rec)
    assert free.children[-1].disabled is False and "Not available" not in _text(free)


def test_guide_line_labels_sit_on_their_lines_on_a_log_axis(gui):
    """Plotly wants log10 of the value for an annotation on a log axis;
    ``add_hline(annotation_text=...)`` hands it the value."""
    _app, _form, figures = gui
    fig = figures.lines_fig([{"x": [1e-5, 1e-2], "y": [1e-20, 1e-4], "name": "kp4"}],
                            logy=True, hlines=[{"y": 1e-15, "text": "1e-15 target"}])
    (note,) = fig.layout.annotations
    assert note.text == "1e-15 target" and note.y == pytest.approx(-15.0, rel=1e-12)
    figures.guide_line(fig, x=1e-4, text="this run", log=True)
    assert fig.layout.annotations[-1].x == pytest.approx(-4.0, rel=1e-12)
    # linear axes keep the value
    lin = figures.lines_fig([{"x": [0, 1], "y": [0, 5], "name": "com"}],
                            hlines=[{"y": 3.0, "text": "3 dB"}])
    assert lin.layout.annotations[0].y == 3.0
    # and the bathtub's Monte-Carlo label is where its line is
    import numpy as np
    from types import SimpleNamespace

    stat = SimpleNamespace(phi_ui=np.linspace(-0.5, 0.5, 9), ber_phi=np.full(9, 1e-6))
    tub = figures.bathtub_fig(stat, mc_ber=1e-4)
    assert tub.layout.annotations[0].y == pytest.approx(-4.0, rel=1e-12)


def test_the_channel_view_does_not_print_minus_infinity(gui):
    app, _form, _fig = gui
    rec = runner.run_from_values(_touchstone(SHORT, rate=32.0, **{"sim.n_symbols": 4000}),
                                 engines=("stat",))
    text = _text(app._PANEL_BY_ID["channel"].render(rec))
    assert "no signal" in text and "file ends below 16.0 GHz" in text
    assert "inf" not in text


def test_the_equaliser_view_shows_the_taps_when_there_is_no_trajectory(gui):
    """The ADC + DSP engine adapts but keeps no tap history: the view was two
    empty charts advising "set dfe.adapt to lms/sign_sign" on a preset whose
    dfe.adapt is lms."""
    app, _form, _fig = gui
    vals = cb.config_to_values(cb.load_preset("PAM4 224G ADC (106 GBd)"))
    vals["sim.n_symbols"] = 20000
    rec = runner.run_from_values(vals, engines=("time",))
    assert rec.ok, rec.error
    assert rec.cfg.rx.dfe.adapt == "lms" and rec.sim.extras.get("w_dfe_hist") is None
    view = app._PANEL_BY_ID["adapt"].render(rec)
    text = _text(view)
    assert "The taps where the run left them" in text
    assert "starting taps" not in text
    fig = view.children[0].figure
    bars = [t for t in fig.data if t.type == "bar"]
    assert len(bars) == 2                                    # FFE and DFE
    assert len(bars[0].y) == len(rec.sim.ffe_taps) == 15
    assert list(bars[0].x)[rec.cfg.rx.ffe.n_pre] == 0        # indexed from the main tap


def test_a_closed_stage_is_not_quoted_as_a_timing_budget(gui):
    """NRZ 16G over 42.8 inches: the CTLE output is closed before the DFE (ISI
    99 %UI). Verdict headed a link passing by 3.3 decades with "TJ@1e-12
    155.7 %UI", and the Jitter view tabled it without comment."""
    import dataclasses

    from halo_serdes_gui.panels import common, jitter, single_run
    rec = runner.run_from_values(
        _values("NRZ 16G mixed-signal", **{"sim.n_symbols": 20000, "sim.pattern": "prbs7"}),
        engines=("time",), collect_jitter=True)
    assert rec.ok, rec.error
    jb = rec.sim.extras["jitter_budget"]
    assert common.eye_closed(jb["ctle"], rec.cfg.ui) and not common.eye_closed(jb["tx"], rec.cfg.ui)
    text = _text(single_run.render(rec))
    assert "eye closed at the ctle output, before the DFE" in text
    assert "%UI" not in text.split("TJ@1e-12")[1][:60]
    assert "the eye is closed at that point of the chain" in _text(jitter.render(rec))
    assert "At chnl, ctle the threshold crossings" in _text(jitter.render(rec))

    # the same run with an open CTLE output: the number, and no note
    rec.sim.extras["jitter_budget"] = {**jb, "chnl": jb["tx"], "ctle": dataclasses.replace(jb["tx"])}
    text = _text(single_run.render(rec))
    assert "eye closed" not in text and "%UI" in text.split("TJ@1e-12")[1][:60]
    assert "the eye is closed" not in _text(jitter.render(rec))
