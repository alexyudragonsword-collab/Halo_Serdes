"""JSON facade — the single entry point for a non-Python UI (Android/Chaquopy).

Everything crosses the boundary as a JSON **string**: Chaquopy marshals
``str <-> String`` for free, while ``dict <-> Map`` needs explicit ``PyObject``
walking. One string-in/string-out signature therefore means one JNI call site,
one place to log or replay calls, and — the reason it lives in this package
rather than in the Android tree — a contract the existing pytest suite can
exercise directly with no device in sight.

Two rules make it work:

* **NumPy never crosses the boundary.** Results stay in the process-side
  registry (``runner._RESULTS``, already used this way by the Dash app) and the
  caller gets a short ``handle``; arrays are fetched by name through
  :func:`series`, decimated first.
* **Errors are data, never exceptions.** A Python exception crossing JNI
  becomes an opaque ``PyException`` on the Kotlin side, so :func:`call` catches
  everything and returns ``{"ok": false, "error": {...}}``.

Response envelope::

    {"ok": true,  "v": 1, "data": {...}, "warnings": [...], "ms": 106}
    {"ok": false, "v": 1, "error": {"kind": ..., "message": ..., "field": ...}}
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import form_meta, runner, studies
from .config_bridge import (
    SECTIONS,
    build_config,
    config_to_values,
    config_to_yaml,
    derived,
    envelope_status,
    load_preset,
    preset_names,
    range_errors,
    yaml_to_config,
    channel_status,
)

#: Bumped when the response shape changes in a way a client must notice.
API_VERSION = 1

#: Hard ceiling on points per 1-D series handed to a UI. A phone chart cannot
#: resolve more, and JSON-parsing more is what makes a UI feel broken.
MAX_SERIES_POINTS = 2048

#: Eye/PDF heatmaps are reduced to at most this grid before transport.
MAX_HEATMAP_ROWS = 256
MAX_HEATMAP_COLS = 128

#: Symbol counts behind the quality tiers, defined here so every UI offers the
#: same three and no client invents its own.
QUALITY_SYMBOLS = {"fast": 20_000, "standard": 100_000, "precise": 500_000}

#: Floor for series a plot spec declares logarithmic. The studies already
#: bottom out here (reach and crosstalk emit 1e-300), but the concatenated-FEC
#: projection underflows to exact zero — which a log axis cannot draw at all.
#: Clamping belongs where the log axis is promised, not in the study, whose
#: zero is an honest "below double precision".
LOG_AXIS_FLOOR = 1e-300

#: log10 clamp for eye densities. Below this the statistical engine has not
#: resolved a probability at all, so it marks absence rather than a value.
EYE_LOG_FLOOR = -18.0


# --------------------------------------------------------------- helpers ---

def _decimate(y: np.ndarray, max_pts: int) -> np.ndarray:
    """Thin a 1-D series to ``max_pts`` preserving extremes.

    Plain striding drops the spikes that matter here (a CDR phase excursion, a
    tap that rang before settling), so each output bucket contributes its min
    and its max in index order — the envelope survives at any zoom level.
    """
    y = np.asarray(y, dtype=np.float64).ravel()
    if y.size <= max_pts:
        return y
    n_buckets = max(max_pts // 2, 1)
    edges = np.linspace(0, y.size, n_buckets + 1, dtype=np.int64)
    out = np.empty(n_buckets * 2, dtype=np.float64)
    for i in range(n_buckets):
        seg = y[edges[i]:edges[i + 1]]
        if seg.size == 0:
            out[2 * i] = out[2 * i + 1] = np.nan
            continue
        lo, hi = seg.min(), seg.max()
        # keep chronological order within the bucket
        out[2 * i], out[2 * i + 1] = (lo, hi) if seg.argmin() <= seg.argmax() else (hi, lo)
    return out


def _reduce_heatmap(z: np.ndarray, max_rows: int, max_cols: int) -> np.ndarray:
    """Block-reduce a 2-D map by **max**, not mean.

    An eye PDF carries its information in the low-probability skirts that set
    BER; averaging washes them out, whereas a block max preserves the tail
    envelope. This is the same reason the Dash figures plot log10 of the PDF.
    """
    z = np.asarray(z, dtype=np.float64)
    rows, cols = z.shape
    r_step = max(1, int(np.ceil(rows / max_rows)))
    c_step = max(1, int(np.ceil(cols / max_cols)))
    if r_step == 1 and c_step == 1:
        return z
    r_trim, c_trim = (rows // r_step) * r_step, (cols // c_step) * c_step
    blocks = z[:r_trim, :c_trim].reshape(
        r_trim // r_step, r_step, c_trim // c_step, c_step)
    return blocks.max(axis=(1, 3))


def _jsonable(obj: Any) -> Any:
    """Convert numpy/tuple/dataclass-ish values into JSON-safe Python."""
    if isinstance(obj, np.ndarray):
        return [_jsonable(v) for v in obj.tolist()]
    if isinstance(obj, (np.floating, np.integer)):
        obj = obj.item()
    if isinstance(obj, float):
        # JSON has no NaN/Infinity; a UI would rather see null than choke
        return obj if np.isfinite(obj) else None
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    return str(obj)          # engine objects (Adc model, Waveform) -> repr


def _series(x, y, max_pts: int = MAX_SERIES_POINTS) -> dict:
    """A plot-ready {x, y} pair, decimated together so they stay aligned."""
    y_arr = np.asarray(y, dtype=np.float64).ravel()
    x_arr = (np.arange(y_arr.size, dtype=np.float64) if x is None
             else np.asarray(x, dtype=np.float64).ravel())
    if y_arr.size > max_pts:
        idx = np.linspace(0, y_arr.size - 1, max_pts).astype(np.int64)
        x_arr, y_arr = x_arr[idx], y_arr[idx]
    return {"x": _jsonable(x_arr), "y": _jsonable(y_arr)}


# ------------------------------------------------------- config methods ---

def _m_schema(_payload: dict) -> dict:
    """The form spec that drives an auto-generated settings UI.

    ``SECTIONS`` is already pure JSON data (path/label/kind/scale/options), so
    it ships verbatim — the client builds every widget from it and no field
    definition is duplicated outside Python.
    """
    from .config_bridge import CONFIGS_DIR, bundled_channels, bundled_clock_profiles

    return {"sections": _jsonable(SECTIONS),
            # the link as a chain of stages over those sections, and the
            # show-when rules of sections and stages (fields carry their own)
            "stages": [{"id": sid, "title": title, "sections": secs,
                        "show_if": _jsonable(form_meta.STAGE_SHOW_IF.get(sid))}
                       for sid, title, secs in form_meta.STAGES],
            "section_show_if": _jsonable(form_meta.SECTION_SHOW_IF),
            "presets": preset_names(),
            # Touchstone files this build ships. Listed here because on a
            # phone they are otherwise unreachable: they live in the app's
            # private storage, which the system document picker cannot browse,
            # and only one of the three is named by any preset.
            "channels": bundled_channels(),
            # Clock phase-noise profiles this build ships; the same list the
            # ``tx.clock.file`` pick list is built from, with sizes.
            "clock_profiles": bundled_clock_profiles(),
            # Advertised, not hardcoded by the client. Adding a study to
            # studies.py with a label and a plot spec makes it appear in every
            # UI with no change on the other side of the bridge.
            "studies": [{"name": n, "title": t, "blurb": b,
                         "needs_time": n in _TIME_STUDIES,
                         "plots": studies.STUDY_PLOTS.get(n, [])}
                        for n, (t, b) in studies.STUDY_LABELS.items()],
            # Where the presets were found. A one-entry `presets` list means
            # configs/ was not shipped; reporting the path it looked at turns
            # that from a mystery into a packaging bug you can see.
            "configs_dir": str(CONFIGS_DIR),
            "api_version": API_VERSION}


def _m_preset(payload: dict) -> dict:
    """A preset's form values (the first preset when no name is given)."""
    name = payload.get("name") or preset_names()[0]
    return {"name": name, "values": _jsonable(config_to_values(load_preset(name)))}


def _m_derive(payload: dict) -> dict:
    """Validate + derive without running anything (sub-millisecond).

    Field errors come back keyed by dotted path where the message names one, so
    the client can mark the offending input rather than showing a dialog.
    """
    values = payload.get("values") or {}
    # what the form hides for these values (form_meta's rules, evaluated here
    # so no client carries a second evaluator); valid or not, the form is
    # still on screen
    hidden = form_meta.hidden(values, SECTIONS)
    # a value outside its bound names its own input (the config's message
    # names the dataclass field, "adc.n_bits", not the form's path)
    out_of_range = range_errors(values)
    if out_of_range:
        return {"valid": False, "field_errors": out_of_range, "hidden": hidden}
    try:
        cfg = build_config(values)
    except Exception as exc:
        msg = str(exc)
        field = next((p for p in (values or {}) if p and p in msg), None)
        return {"valid": False, "field_errors": {field or "_form": msg}, "hidden": hidden}
    level, message = envelope_status(cfg)
    return {"valid": True, "field_errors": {}, "hidden": hidden,
            "derived": _jsonable(derived(cfg)),
            "channel": _channel_status(cfg),
            "envelope": {"level": level, "message": message}}


def _channel_status(cfg) -> dict:
    """Whether this config's channel file is reachable -- one ``stat``, no read
    (``config_bridge.channel_status``, which also holds the reasons).
    ``derive`` runs on every edit of the form, so it does not open the file;
    ``import_touchstone`` and a run's warnings say what is in it."""
    st = channel_status(cfg)
    return {"ok": st["ok"], "message": st["message"]}


def _m_to_yaml(payload: dict) -> dict:
    """The form values as YAML; raises like ``derive`` on an invalid form."""
    return {"text": config_to_yaml(build_config(payload.get("values") or {}))}


def _m_from_yaml(payload: dict) -> dict:
    """Form values from YAML text, through the strict config builder."""
    return {"values": _jsonable(config_to_values(yaml_to_config(payload["text"])))}


# ------------------------------------------------------ compute methods ---

def _m_run_stat(payload: dict) -> dict:
    """Statistical engine — the interactive path (~0.1 s desktop, ~0.4 s ARM)."""
    rec = runner.run_from_values(payload.get("values") or {}, engines=("stat",))
    if not rec.ok:
        raise _RecordError(rec)
    s = rec.stat
    return {"handle": rec.id,
            "ber": _jsonable(s.ber), "ser": _jsonable(s.ser),
            "best_phi": int(s.best_phi),
            "bathtub": _series(s.phi_ui, np.maximum(s.ber_phi, 1e-30)),
            "elapsed_s": rec.elapsed_s,
            "warnings": rec.warnings}


def _m_run_com(payload: dict) -> dict:
    """802.3 COM of the form's channel and receiver (no simulation)."""
    from halo_serdes.analysis.com import compute_com
    from halo_serdes.channel import ChannelModel

    cfg = build_config(payload.get("values") or {})
    r = compute_com(ChannelModel.from_config(cfg), cfg)
    return {"com_db": _jsonable(r.com_db), "a_signal": _jsonable(r.a_signal),
            "a_noise": _jsonable(r.a_noise), "fom_db": _jsonable(r.fom_db),
            "fom_isi": _jsonable(r.fom_isi), "fom_xtalk": _jsonable(r.fom_xtalk),
            "fom_noise": _jsonable(r.fom_noise),
            "fom_jitter": _jsonable(r.fom_jitter),
            "detail": _jsonable(r.detail),
            "summary": r.summary()}


#: Studies whose record must come from the time-domain engine.
#:
#: Advertised to clients rather than kept here alone, because the difference is
#: minutes: every other study runs the statistical engine (~0.4 s on ARM) while
#: this one replays a bit-true datapath and needs a full time-domain run first.
#: A client that knows can hand back a handle from a run the user already paid
#: for, instead of starting a second one inside a call with no progress and no
#: cancel.
_TIME_STUDIES = {"fixedpoint"}

#: studies.* take a record; fec_projection is config-independent.
_STUDIES = {
    "reach": studies.reach_study, "crosstalk": studies.crosstalk_study,
    "multilane": studies.multilane_study, "com": studies.com_study,
    "fixedpoint": studies.fixedpoint_study, "jtol": studies.jtol_study,
    "jtol_stat": studies.jtol_stat_study,
    "optical": studies.optical_study, "tdecq": studies.tdecq_study,
    "seeds": studies.seeds_study,
}


def _m_study(payload: dict) -> dict:
    """Run one sweep. All of them return flat dicts of <=40-point arrays.

    The studies' own ``{"error": ...}`` convention marks *unsupported
    configurations* (e.g. a reach sweep needs an analytic channel), which is
    information, not a failure — it is relayed as ``note`` so a client shows an
    explanatory card rather than a red error.
    """
    name = payload.get("name")
    if name == "fec":
        plots = studies.STUDY_PLOTS["fec"]
        return {"name": name, "plots": plots,
                "data": _clamp_log_axes(_jsonable(studies.fec_projection()), plots)}
    fn = _STUDIES.get(name)
    if fn is None:
        raise ValueError(f"unknown study {name!r}; "
                         f"expected one of {sorted(_STUDIES) + ['fec']}")
    handle = payload.get("handle")
    rec = runner.get(handle) if handle else None
    if rec is None:
        # a study this configuration cannot run says so now, not after the
        # engine run it would have needed
        why = studies.unsupported(name, build_config(payload.get("values") or {}))
        if why:
            return {"name": name, "handle": None, "note": why, "data": {}, "plots": []}
        engines = ("time",) if name in _TIME_STUDIES else ("stat",)
        rec = runner.run_from_values(payload.get("values") or {}, engines=engines)
        if not rec.ok:
            raise _RecordError(rec)
    out = fn(rec)
    if "error" in out:
        return {"name": name, "handle": rec.id, "note": out["error"],
                "data": {}, "plots": []}
    plots = studies.STUDY_PLOTS.get(name, [])
    return {"name": name, "handle": rec.id,
            "data": _clamp_log_axes(_jsonable(out), plots), "plots": plots}


def _clamp_log_axes(data: dict, plots: list[dict]) -> dict:
    """Lift series on declared-log axes off zero, so the axis is drawable."""
    keys = {k for p in plots for k in ([p["x"]] if p.get("x_log") else [])
            + (p["y"] if p.get("y_log") else [])}
    for k in keys:
        seq = data.get(k)
        if isinstance(seq, list):
            data[k] = [None if v is None else max(float(v), LOG_AXIS_FLOOR)
                       for v in seq]
    return data


def _m_series(payload: dict) -> dict:
    """Fetch one named array from a stored result, decimated for transport."""
    rec = runner.get(payload.get("handle"))
    if rec is None:
        raise KeyError(f"unknown handle {payload.get('handle')!r}")
    key = payload.get("key")
    max_pts = int(payload.get("max_points") or MAX_SERIES_POINTS)

    if key == "stat_eye":
        if rec.stat is None:
            raise ValueError("no statistical result on this handle")
        z = _reduce_heatmap(rec.stat.eye_pdf, MAX_HEATMAP_ROWS, MAX_HEATMAP_COLS)
        # log scale: the informative range is the low-probability skirt
        z = np.log10(np.maximum(z, 10.0 ** EYE_LOG_FLOOR))
        # Report the range the data actually occupies, plus the clamp floor.
        #
        # This used to declare a fixed -12..0. Neither end was real: a typical
        # eye tops out near -2.7 (so the top third of any colour ramp went
        # unused) and a third of the cells sit at the -18 clamp, well below the
        # stated minimum. A client colouring by the declared range produced a
        # washed-out picture that also implied the floor cells held a
        # measured value.
        #
        # Cells at `floor` are not a small probability — they are "no
        # probability resolved on this grid", which a renderer should show as
        # absence rather than as the darkest colour in the scale.
        above = z[z > EYE_LOG_FLOOR]
        return {"kind": "heatmap", "z": _jsonable(z),
                "floor": EYE_LOG_FLOOR,
                "zmin": float(above.min()) if above.size else EYE_LOG_FLOOR,
                "zmax": float(z.max()),
                "rows": int(z.shape[0]), "cols": int(z.shape[1])}
    if key == "bathtub":
        if rec.stat is None:
            raise ValueError("no statistical result on this handle")
        return {"kind": "series",
                **_series(rec.stat.phi_ui, np.maximum(rec.stat.ber_phi, 1e-30), max_pts)}
    if rec.sim is not None and key in ("phase_track", "pd_hist", "y_slicer"):
        arr = (rec.sim.y_slicer if key == "y_slicer"
               else rec.sim.extras.get(key))
        if arr is None:
            raise ValueError(f"{key!r} not captured for this run")
        return {"kind": "series", "x": None,
                "y": _jsonable(_decimate(np.asarray(arr), max_pts))}
    raise ValueError(f"unknown series key {key!r}")


def _m_result(payload: dict) -> dict:
    """Summarise a stored record — whichever engines actually ran on it.

    ``poll`` hands back a handle and stops there; without this there is no way
    to read what a finished time-domain run produced. Kept separate from
    ``start_time_run`` so a result survives the job being polled to completion
    and can be re-read after a rotation.

    ``n_errors`` and ``n_checked`` are reported next to the BER, not buried.
    A time-domain BER is a ratio of counted errors, and this project has
    already been misled once by a difference computed on four of them: at
    20 000 symbols a comfortable link produces *zero* errors, and the honest
    reading of that is "below what this run can measure", not 0.0.
    """
    rec = runner.get(payload.get("handle"))
    if rec is None:
        raise KeyError(f"unknown handle {payload.get('handle')!r}")
    out: dict[str, Any] = {"handle": rec.id, "engines": list(rec.engines),
                           "elapsed_s": rec.elapsed_s,
                           "warnings": rec.warnings,
                           "series": []}
    if rec.stat is not None:
        out["stat"] = {"ber": _jsonable(rec.stat.ber),
                       "ser": _jsonable(rec.stat.ser),
                       "best_phi": int(rec.stat.best_phi)}
        out["series"] += ["bathtub", "stat_eye"]
    if rec.sim is not None:
        b = rec.sim.ber
        out["sim"] = {
            "ber": _jsonable(b.ber), "ser": _jsonable(rec.sim.ser),
            "n_errors": int(b.n_errors), "n_checked": int(b.n_checked),
            # Two different numbers, both wanted. The engine discards
            # warm-up and trailing partial symbols, so a "fast" run reports
            # ~14 000 of the 20 000 the tier promised; showing only the
            # requested figure would overstate what was measured.
            "n_symbols": int(rec.sim.n_symbols),
            "n_requested": int(rec.cfg.sim.n_symbols),
            "slicer_snr_db": _jsonable(rec.sim.slicer_snr_db),
            "sample_phase": int(rec.sim.sample_phase),
            # An upper bound when nothing went wrong: with zero errors the
            # measurement says only "better than roughly 1/n_checked".
            "ber_is_upper_bound": b.n_errors == 0,
        }
        out["series"] += [k for k in ("y_slicer", "phase_track", "pd_hist")
                          if k == "y_slicer" or k in rec.sim.extras]
    return out


def _m_release(payload: dict) -> dict:
    """Forget a stored result so its arrays can be freed."""
    rid = payload.get("handle")
    runner._RESULTS.pop(rid, None)
    if rid in runner._ORDER:
        runner._ORDER.remove(rid)
    return {"released": rid}


# --------------------------------------------------- long-running jobs ---

@dataclasses.dataclass
class _Job:
    """A background run as ``poll`` reports it.

    ``record`` is the run's registry id whether it succeeded or not (``handle``
    is set only on success, which is what the phone reads); ``values`` are the
    form values it ran with. Both are for an in-process client -- the desktop
    GUI shows a failed run's error from its record and keeps the values for
    its history -- and neither crosses the JSON boundary."""
    id: str
    state: str = "queued"           # queued | running | done | error | cancelled
    stage: str = ""
    fraction: float | None = None   # of the receiver loop; None outside it
    handle: str | None = None
    error: dict | None = None
    started: float = 0.0
    elapsed_s: float = 0.0
    cancel: threading.Event = dataclasses.field(default_factory=threading.Event)
    record: str | None = None
    values: dict = dataclasses.field(default_factory=dict)
    #: what ``start_task``'s function returned (in-process clients only)
    result: Any = None
    kind: str = "run"               # run | task (start_task)

    @property
    def active(self) -> bool:
        """Queued or running: not yet finished one way or another."""
        return self.state in ("queued", "running")


_JOBS: dict[str, _Job] = {}
_JOBS_LOCK = threading.Lock()


class Busy(RuntimeError):
    """A run is already in progress; ``job`` is its id."""

    def __init__(self, job: str):
        super().__init__(f"a run is already in progress (job {job}); "
                         "cancel it or wait for it to finish")
        self.job = job


def start_job(values: dict, **run_kw) -> _Job:
    """Start ``runner.run_from_values(values, **run_kw)`` on a background
    thread and return its job; :class:`Busy` if one is already running.

    The one job runner for both clients: the phone reaches it through
    ``start_time_run`` (time engine, symbols by quality tier), the desktop GUI
    calls it directly with the form's own engines and symbol count.

    One at a time. Two concurrent runs would share one interpreter and thrash
    the same registry for no gain — numpy releases the GIL, so a single worker
    already leaves the UI thread responsive.
    """
    job = _Job(id=uuid.uuid4().hex[:12], started=time.perf_counter(),
               values=dict(values))
    with _JOBS_LOCK:
        busy = [j for j in _JOBS.values() if j.active]
        if busy:
            raise Busy(busy[0].id)
        _JOBS[job.id] = job
    threading.Thread(target=_run_job, args=(job, job.values, run_kw), daemon=True,
                     name=f"halo-job-{job.id}").start()
    return job


def start_task(fn: Callable[[], Any], stage: str) -> _Job:
    """Run ``fn()`` on the job thread and keep what it returns in
    ``job.result``; :class:`Busy` while a run or another task is going.

    For an in-process client's long call that is not a run -- the desktop
    GUI's studies (0.5-20 s), which used to block a request with no progress
    and no cancel. ``stage`` is what ``poll`` shows meanwhile. A cancel takes
    effect at the study's next ``studies.checkpoint`` (between its engine
    runs); the job then reads "cancelled" and keeps no result.
    """
    job = _Job(id=uuid.uuid4().hex[:12], started=time.perf_counter(), stage=stage,
               kind="task")
    with _JOBS_LOCK:
        busy = [j for j in _JOBS.values() if j.active]
        if busy:
            raise Busy(busy[0].id)
        _JOBS[job.id] = job
    threading.Thread(target=_run_task, args=(job, fn), daemon=True,
                     name=f"halo-task-{job.id}").start()
    return job


def _run_task(job: _Job, fn) -> None:
    """Body of a task's thread: ``fn`` under the job's cancel check."""
    def check() -> None:
        if job.cancel.is_set():
            raise runner.Cancelled()

    job.state = "running"
    try:
        with studies.cancellable(check):
            job.result = fn()
        job.state = "done"
    except runner.Cancelled:
        job.state = "cancelled"
    except Exception as exc:
        job.error = {"kind": type(exc).__name__, "message": str(exc),
                     "field": None, "traceback": traceback.format_exc()}
        job.state = "error"
    finally:
        job.elapsed_s = time.perf_counter() - job.started


def get_job(job_id: str | None) -> _Job | None:
    """The job with this id, or None."""
    return _JOBS.get(job_id) if job_id else None


def active_job() -> _Job | None:
    """The job still queued or running, if any."""
    with _JOBS_LOCK:
        return next((j for j in _JOBS.values() if j.active), None)


def cancel_job(job_id: str | None) -> _Job | None:
    """Ask a job to stop at its next receiver chunk or stage boundary."""
    job = get_job(job_id)
    if job is not None:
        job.cancel.set()
    return job


def _m_start_time_run(payload: dict) -> dict:
    """Start a time-domain run on a background thread and return its job id
    (one at a time; see :func:`start_job`)."""
    active = active_job()
    if active is not None:
        # as a plain RuntimeError: the wire's error kind stays what it was
        raise RuntimeError(str(Busy(active.id)))

    quality = str(payload.get("quality") or "fast")
    if quality not in QUALITY_SYMBOLS:
        raise ValueError(f"unknown quality {quality!r}; "
                         f"expected one of {sorted(QUALITY_SYMBOLS)}")
    values = dict(payload.get("values") or {})
    values["sim.n_symbols"] = str(QUALITY_SYMBOLS[quality])

    try:
        job = start_job(values, engines=("time",))
    except Busy as exc:
        raise RuntimeError(str(exc)) from None
    return {"job": job.id, "quality": quality,
            "n_symbols": QUALITY_SYMBOLS[quality]}


def _run_job(job: _Job, values: dict, run_kw: dict) -> None:
    """Body of the worker thread: run, record the handle or the error, honour
    cancellation at the progress callbacks."""
    def progress(stage: str, fraction: float | None = None) -> None:
        """Runner progress hook: publish the stage, or unwind if cancelled."""
        if job.cancel.is_set():
            raise runner.Cancelled()
        job.stage = stage
        job.fraction = fraction

    job.state = "running"
    try:
        rec = runner.run_from_values(values, progress=progress, **run_kw)
        job.record = rec.id
        if rec.ok:
            job.handle, job.state = rec.id, "done"
        else:
            # the error before the state: a poller that sees "error" reads it
            job.error = {"kind": "engine", "message": rec.error,
                         "field": None, "traceback": rec.tb}
            job.state = "error"
    except runner.Cancelled:
        job.state = "cancelled"
    except Exception as exc:
        job.error = {"kind": type(exc).__name__, "message": str(exc),
                     "field": None, "traceback": traceback.format_exc()}
        job.state = "error"
    finally:
        job.elapsed_s = time.perf_counter() - job.started


def _m_poll(payload: dict) -> dict:
    """State of a background run: stage, fraction, handle when done, error."""
    job = _JOBS.get(payload.get("job"))
    if job is None:
        raise KeyError(f"unknown job {payload.get('job')!r}")
    return {"job": job.id, "state": job.state, "stage": job.stage,
            "fraction": None if job.fraction is None else round(job.fraction, 4),
            "handle": job.handle, "elapsed_s": round(job.elapsed_s, 3),
            "cancel_pending": job.cancel.is_set() and job.state == "running",
            "job_error": job.error}


def _m_cancel(payload: dict) -> dict:
    """Request cancellation. Takes effect at the next receiver chunk
    (``sim.chunk_symbols`` symbols) or stage boundary, whichever comes first.

    (Until 2026-10-05 the receiver kernel was one uninterruptible call and a
    cancel waited for it to return.) ``poll`` still reports ``cancel_pending``
    until the unwind actually happens, which with the default chunk is well
    under a second.
    """
    job = cancel_job(payload.get("job"))
    if job is None:
        raise KeyError(f"unknown job {payload.get('job')!r}")
    return {"job": job.id, "state": job.state,
            "note": "takes effect at the next receiver chunk or stage boundary"}


# ------------------------------------------------------ touchstone import ---

def _m_import_touchstone(payload: dict) -> dict:
    """Describe a Touchstone file so a client can confirm before adopting it.

    Read through the same loader the engine uses, so anything this accepts the
    engine accepts.

    The number that matters most is not the insertion loss — it is the file's
    own frequency span. Measured `.s4p` files routinely stop well below the
    Nyquist of the config they get pointed at (the bundled peters set ends near
    15 GHz), and beyond it the channel model passes nothing (transmission
    filled with zero, reflections extrapolated). That still produces a plot
    and a BER, so nothing on screen would otherwise say the signal above the
    file's band was removed rather than measured. `extrapolated` does, and
    `note` words it (until 2026-12-30 this said the model "extrapolates
    conservatively" and the phone called the loss "extrapolated, not
    measured"; there is no loss there to extrapolate).
    """
    from halo_serdes.channel import ChannelModel, import_diff_network

    path = str(payload.get("path") or "")
    if not path:
        raise ValueError("path is required")
    if not Path(path).is_file():
        raise FileNotFoundError(f"no such file: {path}")

    cfg = build_config(payload.get("values") or {})

    # The raw network first: once ChannelModel has interpolated onto its own
    # grid the file's real span is gone.
    sdd = import_diff_network(path, renumber=cfg.channel.renumber,
                              lane=cfg.channel.lane)
    file_f_max = float(np.max(sdd.f))
    nyq = float(cfg.f_nyquist)

    f_max = cfg.channel.f_max or (4.0 * nyq)
    ch = ChannelModel.from_touchstone(
        path, f_max=f_max, n_freq=cfg.channel.n_freq,
        zs_diff=cfg.channel.zs_diff, zl_diff=cfg.channel.zl_diff,
        renumber=cfg.channel.renumber, lane=cfg.channel.lane)

    il = ch.insertion_loss_db()
    idx = int(np.argmin(np.abs(ch.f - nyq)))
    beyond = bool(nyq > file_f_max)
    return _jsonable({
        "file": path,
        "name": ch.name,
        "file_f_max_ghz": file_f_max / 1e9,
        "n_freq": int(ch.f.size),
        "nyquist_ghz": nyq / 1e9,
        # None past the file's band: the model's transmission is zero there
        # (``interp_s2p``), which is no loss to quote (it went out as -inf,
        # null in JSON, and the phone printed "NaN dB" until 2026-12-30)
        "il_db_at_nyquist": None if beyond else float(il[idx]),
        # True when the config asks the model about frequencies the file does
        # not contain, so the client can say where the number came from.
        "extrapolated": beyond,
        # what to tell the user about the file, worded once for every client
        "note": channel_status(
            dataclasses.replace(cfg, topology=None, channel=dataclasses.replace(
                cfg.channel, kind="touchstone", file=path)), read=True)["note"],
    })


# --------------------------------------------------------------- dispatch ---

class _RecordError(Exception):
    """A failed RunRecord carried as an exception so :func:`call` can shape it."""

    def __init__(self, rec):
        super().__init__(rec.error or "run failed")
        self.rec = rec


_METHODS = {
    "schema": _m_schema, "preset": _m_preset, "derive": _m_derive,
    "to_yaml": _m_to_yaml, "from_yaml": _m_from_yaml,
    "run_stat": _m_run_stat, "run_com": _m_run_com, "study": _m_study,
    "series": _m_series, "result": _m_result, "release": _m_release,
    "start_time_run": _m_start_time_run, "poll": _m_poll, "cancel": _m_cancel,
    "import_touchstone": _m_import_touchstone,
}


def methods() -> list[str]:
    """Names accepted by :func:`call`."""
    return sorted(_METHODS)


def call(method: str, payload_json: str = "{}") -> str:
    """Dispatch one request. Never raises — failures come back as data."""
    t0 = time.perf_counter()
    try:
        payload = json.loads(payload_json) if payload_json else {}
        fn = _METHODS.get(method)
        if fn is None:
            raise ValueError(f"unknown method {method!r}; expected one of {methods()}")
        data = fn(payload)
        warns = data.pop("warnings", []) if isinstance(data, dict) else []
        return json.dumps({"ok": True, "v": API_VERSION, "data": data,
                           "warnings": warns,
                           "ms": round((time.perf_counter() - t0) * 1e3, 1)},
                          allow_nan=False)
    except _RecordError as exc:
        rec = exc.rec
        kind = "config" if (rec.error or "").startswith("config error:") else "engine"
        return json.dumps({"ok": False, "v": API_VERSION,
                           "error": {"kind": kind, "message": rec.error,
                                     "field": None, "traceback": rec.tb}})
    except Exception as exc:
        return json.dumps({"ok": False, "v": API_VERSION,
                           "error": {"kind": type(exc).__name__,
                                     "message": str(exc), "field": None,
                                     "traceback": traceback.format_exc()}})
