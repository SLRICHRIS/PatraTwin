"""Streamlit views. Only validated measurements reach a plant's observation panel."""

import base64
import html
from datetime import UTC, datetime
from functools import lru_cache
from math import isfinite
from pathlib import Path

import streamlit as st

from . import evidence
from .engine import Assessment, assess
from .monitor import CHECK_WINDOW
from .sources import Batch, SourceError, csv_bytes, parse
from .twins import IST, PLANTS, Twin, captured

ASSETS = Path(__file__).resolve().parent.parent / "assets"


@lru_cache
def asset(name: str):
    return "data:image/svg+xml;base64," + base64.b64encode((ASSETS / name).read_bytes()).decode()


def header():
    styles = (ASSETS / "style.css").read_text()
    st.html("<style>" + styles + ":root{--pot:url(" + asset("pot.svg") + ")}</style>")
    st.html(f"""<div class="pt-hero">
      <img src="{asset("greenhouse.svg")}" alt="">
      <div class="cap">Greenhouse &nbsp; / &nbsp; Tomatoes</div>
      <div class="wordmark" role="heading" aria-level="1">PatraTwin</div>
      <div class="sub">Root-zone monitoring for nine plant twins</div></div>""")


def badge(label: str):
    tone = {
        "Fresh probe": "good",
        "Fresh visit": "good",
        "Stale probe": "warn",
        "Stale visit": "warn",
        "Missed view": "warn",
        "Invalid probe": "bad",
        "On hold": "warn",
        "Local review": "warn",
        "Monitor": "good",
    }.get(label, "")
    return f'<span class="pt-badge {tone}">{html.escape(label)}</span>'


def head(title: str, status: str = ""):
    st.html(
        f'<div class="pt-head"><span class="heading">{html.escape(title)}</span>{badge(status) if status else ""}</div>'
    )


def lines(rows: dict):
    st.html(
        '<div class="pt-lines">'
        + "".join(
            f"<div><span>{html.escape(k)}</span><b>{html.escape(str(v))}</b></div>"
            for k, v in rows.items()
        )
        + "</div>"
    )


def box(title: str, description: str):
    st.html(f'<div class="pt-box"><b>{html.escape(title)}</b>{html.escape(description)}</div>')


def time_text(e: dict):
    return captured(e).astimezone(IST).strftime("%d %b %Y, %H:%M:%S")


def summary(twins: list[Twin], batch: Batch):
    probes = sum(p.moisture is not None for p in twins)
    visits = sum(p.visit_status == "Fresh visit" for p in twins)
    latest = captured(batch.events[0]).astimezone(IST).strftime("%H:%M:%S") if batch.events else "—"
    stats = [
        ("Fresh probes", f"{probes} <small>/ 9</small>"),
        ("Recent robot visits", f"{visits} <small>/ 9</small>"),
        ("Events in view", str(len(batch.events))),
        ("Latest capture · IST", latest),
    ]
    st.html(
        '<div class="pt-count">'
        + "".join(
            f"<div><span>{label}</span><strong>{value}</strong></div>" for label, value in stats
        )
        + "</div>"
    )


def select_plant(plant: str):
    st.session_state.selected = plant


def change_page(page: str):
    st.session_state.page = page


def _assessment(twin: Twin, path: str) -> Assessment:
    """Assess only the current local observation, without caching a prior decision."""
    if not path:
        return Assessment(
            twin.plant,
            "Forecast and dose review require a verified local ledger. "
            "Public feeds and file reviews show observations only.",
        )
    if not twin.probes:
        return Assessment(twin.plant, f"Waiting for a local reading from {twin.channel}.")
    if twin.moisture is None:
        return Assessment(
            twin.plant, "Check the probe. A valid reading within two minutes is required."
        )
    failure = Assessment(
        twin.plant, "Local evidence could not be verified. Check the field ledger."
    )
    try:
        probe_id = twin.probes[0]["event_id"]
        with evidence.ledger(path) as db:
            view = assess(db, twin.plant, twin.now, expected_probe=probe_id)
        if view.plant != twin.plant or view.status not in {"hold", "monitor", "review"}:
            return failure
        if view.status != "hold" and view.probe_id != probe_id:
            return failure
        if view.status == "review":
            if (
                type(view.dose_ml) not in (float, int)
                or not isfinite(view.dose_ml)
                or view.dose_ml <= 0
                or not view.plan
                or view.plan.get("dose_ml") != view.dose_ml
            ):
                return failure
        return view
    except Exception:
        # Do not expose a local path, evidence payload or database exception to the UI.
        return failure


def _field_status(view: Assessment) -> str:
    return {"hold": "On hold", "monitor": "Monitor", "review": "Local review"}[view.status]


def _forecast_text(view: Assessment) -> str:
    return f"{view.forecast_ml:.1f} mL" if view.forecast_ml is not None else "Withheld"


def _explain_engine():
    with st.expander("How the local digital twin works"):
        st.markdown(
            "**Tomato profile** links each pot to its cultivar, observed growth stage and "
            "measured canopy.  \n"
            "**Water balance** uses greenhouse humidity, air temperature and irradiance to "
            "estimate water loss alongside metered inflow and reviewed drainage rates.  \n"
            "**State estimation** combines the balance with a calibrated probe and checks for "
            "jumps, drift and stuck readings. Separate weighings check storage accuracy.  \n"
            "**Hybrid prediction** adds a learned correction to the 30-minute no-water "
            "forecast. The local record can show each contribution.  \n"
            "**Uncertainty checks** track forecast errors, interval coverage and bias. "
            "Insufficient evidence or an alarm can block review.  \n"
            "**Response learning** estimates retention after verified metered deliveries.  \n"
            "**Watering review** compares no water, one pulse now and a possible delay. "
            "Only a unique immediate choice can go to a local operator for review."
        )
        st.caption(
            "Public feeds and uploaded files show observations only. "
            "This dashboard cannot approve watering or send a command."
        )


def _quantity(value, unit="", spec=".2f"):
    if type(value) not in (int, float) or not isfinite(value):
        return "—"
    return f"{value:{spec}}{unit}"


def _local_time(value):
    if not value:
        return "—"
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(IST).strftime("%d %b, %H:%M:%S") if at.tzinfo else "—"
    except (ValueError, TypeError, OverflowError):
        return "—"


def _terms(values: dict, unit: str):
    labels = {
        "vpd": "Vapour pressure deficit",
        "physics": "Water balance",
        "change_15m": "Change over 15 minutes",
        "change_30m": "Change over 30 minutes",
        "hour_sin": "Time of day · sine",
        "hour_cos": "Time of day · cosine",
        "air_c": "Air temperature",
        "rh_pct": "Relative humidity",
        "light_klx": "Illuminance",
        "leaf_minus_air_c": "Leaf minus air temperature",
        "visit_age_min": "Age of robot visit",
    }
    lines(
        {
            labels.get(name, name.replace("_", " ").capitalize()): _quantity(value, unit, "+.3f")
            for name, value in values.items()
        }
    )


def _trace_panel(trace: dict):
    with st.expander("Tomato profile and greenhouse climate"):
        crop, weather = st.columns(2)
        with crop:
            lines(
                {
                    "Cultivar": trace.get("cultivar") or "—",
                    "Growth stage": (trace.get("stage") or "—").replace("_", " ").capitalize(),
                    "Days after transplant": _quantity(trace.get("days_after_transplant"), "", "d"),
                    "Water-loss model updates": _quantity(trace.get("rls_updates"), "", "d"),
                }
            )
        with weather:
            lines(
                {
                    "Climate record": trace.get("climate_id") or "—",
                    "Climate capture · IST": _local_time(trace.get("climate_utc")),
                    "Vapour pressure deficit": _quantity(trace.get("vpd_kpa"), " kPa"),
                    "Irradiance": _quantity(trace.get("radiation_w_m2"), " W/m²"),
                }
            )

    if trace.get("et_terms_ml_h") or trace.get("terms_ml"):
        with st.expander("Water loss and forecast contributions"):
            loss, forecast = st.columns(2)
            with loss:
                st.markdown("**Estimated evapotranspiration**")
                if trace.get("et_terms_ml_h"):
                    _terms(trace["et_terms_ml_h"], " mL/h")
                lines(
                    {
                        "Evapotranspiration rate": _quantity(trace.get("et_ml_h"), " mL/h"),
                        "Drainage rate": _quantity(trace.get("drainage_ml_h"), " mL/h"),
                        "Balance forecast · 30 min": _quantity(trace.get("physics_ml"), " mL"),
                    }
                )
                st.caption("The balance forecast holds the latest greenhouse climate constant.")
                if trace.get("target_ml") is not None:
                    st.markdown("**Reviewed storage limits**")
                    lines(
                        {
                            "Low threshold": _quantity(trace.get("lower_ml"), " mL"),
                            "Target": _quantity(trace.get("target_ml"), " mL"),
                            "Upper limit": _quantity(trace.get("upper_ml"), " mL"),
                        }
                    )
            with forecast:
                st.markdown("**Storage after 30 minutes without watering**")
                if trace.get("terms_ml"):
                    _terms(trace["terms_ml"], " mL")
                    st.caption(
                        "The balance and signed corrections add up to the forecast before "
                        "display rounding. These contributions do not establish causation."
                    )
                else:
                    st.caption("Waiting for an eligible forecast.")


def _check_panel(view: Assessment):
    ref, monitor = view.reference or {}, view.monitoring or {}
    with st.expander("Independent weighing and forecast checks"):
        scale, model = st.columns(2)
        with scale:
            st.markdown("**Probe against scale**")
            lines(
                {
                    "Held-out weighings": _quantity(ref.get("count"), "", "d"),
                    "Mean absolute error": _quantity(ref.get("mae_ml"), " mL"),
                    "Mean bias · probe minus scale": _quantity(ref.get("bias_ml"), " mL", "+.2f"),
                    "Largest absolute error": _quantity(ref.get("worst_ml"), " mL"),
                    "Approved tolerance": _quantity(ref.get("tolerance_ml"), " mL"),
                    "Reference check": {True: "Passed", False: "Pending or outside tolerance"}.get(
                        ref.get("passed"), "—"
                    ),
                }
            )
            st.caption("These checks use separate weighings reserved for validation.")
        with model:
            st.markdown("**Forecast reliability**")
            lines(
                {
                    "Peak probe discrepancy": _quantity(
                        (view.trace or {}).get("max_abs_innovation"), " SD"
                    ),
                    "Scored forecasts": _quantity(monitor.get("count"), "", "d"),
                    "Recent interval coverage": _quantity(monitor.get("coverage"), "", ".1%"),
                    "Release margin": _quantity(view.base_margin_ml, " mL"),
                    "Current margin": _quantity(
                        view.margin_ml if view.margin_ml is not None else monitor.get("margin_ml"),
                        " mL",
                    ),
                    "State allowance": _quantity(
                        (view.trace or {}).get("state_allowance_ml"), " mL"
                    ),
                    "Outcomes in margin window": _quantity(monitor.get("window_count"), "", "d"),
                    "First drift alarm · outcome": _quantity(monitor.get("alarm_at"), "", "d"),
                }
            )
            if monitor.get("drift"):
                box("Forecast review required", monitor.get("reason") or "Drift alarm")
            st.caption(
                f"Coverage uses the original forecast margins for up to {CHECK_WINDOW} "
                "recent outcomes. The storage range also includes state uncertainty."
            )


def _comparison_panel(plan: dict, review: bool):
    labels = {"none": "No water", "now": "One pulse now", "later": "One pulse after 15 min"}
    rows = []
    for s in plan.get("scenarios") or ():
        if s.get("timing") not in labels:
            continue
        row = {"Alternative": labels[s["timing"]]}
        if review:
            row["Compared volume · mL"] = _quantity(s.get("dose_ml"), "", "")
        for label, prefix in (("15 min · mL", "mid"), ("30 min · mL", "end")):
            lo = _quantity(s.get(prefix + "_low_ml"))
            hi = _quantity(s.get(prefix + "_high_ml"))
            row[label] = f"{lo}–{hi}" if "—" not in (lo, hi) else "—"
        row["Score · mL"] = _quantity(s.get("cost_ml"))
        row["Tied volumes"] = {True: "Yes", False: "No"}.get(s.get("tied"), "—")
        rows.append(row)
    if rows:
        with st.expander("Conditional watering comparisons"):
            st.caption(
                "These are conditional storage bounds. No water is scheduled. "
                "The midpoint assumes a linear no-water trend. Each pulse reserves "
                "full headroom and receives retention credit only after settling."
            )
            st.table(rows)
            st.caption(
                "Lower scores favour smaller target errors, less shortfall and less water "
                "lost. A tie or a delayed choice requires fresh evidence."
            )


def _field_record(twin: Twin, path: str):
    view = _assessment(twin, path)
    with st.container(border=True):
        head(twin.plant + "   /   Field assessment", _field_status(view))
        state, prediction = st.columns(2)
        with state:
            rows = {
                "Calibration profile": view.profile_id or "Unverified",
                "Estimated storage": f"{view.estimate_ml:.1f} mL"
                if view.estimate_ml is not None
                else "—",
                "State uncertainty · SD": f"{view.sd_ml:.2f} mL" if view.sd_ml is not None else "—",
                "Usable responses": view.count if view.count is not None else "—",
                "Net retention": f"{view.gain:.1%}" if view.gain is not None else "—",
            }
            lines(rows)
        with prediction:
            model = {"probe": "Probe", "robot": "Probe + robot"}.get(view.variant, "—")
            rows = {
                "30 min without watering": _forecast_text(view),
                "Storage range": f"{view.low_ml:.1f}–{view.high_ml:.1f} mL"
                if view.low_ml is not None and view.high_ml is not None
                else "—",
                "Model inputs": model,
                "Forecast for · IST": _local_time(view.forecast_for),
            }
            if view.status == "review":
                # Preserve the planner's meter grid. Rounding could invalidate the dose.
                rows["Candidate for review only"] = _quantity(view.dose_ml, " mL", "")
            lines(rows)
        box(_field_status(view), view.reason)
        if path:
            if view.trace:
                _trace_panel(view.trace)
            if view.reference or view.monitoring:
                _check_panel(view)
            if view.plan:
                _comparison_panel(view.plan, view.status == "review")
        _explain_engine()


def greenhouse(twins: list[Twin], batch: Batch, local_path: str = ""):
    summary(twins, batch)
    current = st.session_state.get("selected", "P5")
    left, right = st.columns([1.56, 1], gap="medium")
    with left, st.container(border=True, key="map"):
        head("Plant map", "3 × 3 layout")
        st.caption("Select a pot to inspect its measurements and assigned hardware.")
        for i in range(0, 9, 3):
            columns = st.columns(3, gap="small")
            for column, p in zip(columns, twins[i : i + 3], strict=True):
                label = (
                    f"{p.moisture:.1f}%"
                    if p.moisture is not None
                    else {"Invalid probe": "Invalid", "Stale probe": "Stale"}.get(
                        p.status, p.channel
                    )
                )
                with column:
                    st.button(
                        f"**{p.plant}** {label}",
                        width="stretch",
                        key="select_" + p.plant,
                        type="primary" if current == p.plant else "secondary",
                        on_click=select_plant,
                        args=(p.plant,),
                    )
        st.html(
            '<div class="pt-kicker"><span>CH = probe channel</span><b>Selected pot · '
            + current
            + "</b></div>"
        )
    twin = next(p for p in twins if p.plant == current)
    view = _assessment(twin, local_path)
    with right, st.container(border=True, key="panel"):
        head(twin.plant + " overview", twin.status)
        st.caption(f"Probe {twin.channel}   /   Valve {twin.valve}   /   Mapping v1")
        probe = twin.probes[0] if twin.probes else None
        lines(
            {
                "Moisture index": f"{twin.moisture:.1f}%" if twin.moisture is not None else "—",
                "Last probe · IST": time_text(probe) if probe else "No sample",
                "Observer R01": twin.visit_status,
                "30 min without watering": _forecast_text(view),
            }
        )
        box("Field assessment · " + _field_status(view), view.reason)
        st.button(
            "Open plant record" if twin.probes or twin.visits else "Connect a data source",
            type="primary",
            width="stretch",
            on_click=change_page,
            args=("Record" if twin.probes or twin.visits else "Pipeline",),
        )
    attention = [
        f"{p.plant} · {p.status}" for p in twins if p.status in {"Invalid probe", "Stale probe"}
    ]
    if attention:
        st.warning("Check probes   /   " + "   ·   ".join(attention))
    _explain_engine()


def choose(twins: list[Twin]):
    selected = st.session_state.get("selected", "P5")
    plant = st.selectbox("Plant record", PLANTS, index=PLANTS.index(selected))
    st.session_state.selected = plant
    return next(t for t in twins if t.plant == plant)


def record(twins: list[Twin], local_path: str = ""):
    p = choose(twins)
    left, right = st.columns(2)
    with left, st.container(border=True):
        head(p.plant + "   /   Fixed probe", p.status)
        data = {
            "Channel": p.channel,
            "Calibration ID": f"CAL-{p.plant}-1",
            "Mapped outlet": p.valve,
        }
        if p.probes:
            observation = p.probes[0]
            data.update(
                {
                    "Last capture · IST": time_text(observation),
                    "Raw ADC": observation["raw"],
                    "Quality": observation["quality"],
                    "Last recorded moisture": f"{observation['moisture']:.2f}%"
                    if observation["quality"] == "ok"
                    else "Unavailable",
                }
            )
        lines(data)
        if not p.probes:
            st.caption("No probe record for this pot.")
    with right, st.container(border=True):
        head("Observer robot", p.visit_status)
        if not p.visits:
            box(
                "No visit on record",
                "A visit is linked by plant ID, visit ID, capture time and map revision.",
            )
        else:
            v = p.visits[0]
            data = {"Visit ID": v["visit_id"], "Last capture · IST": time_text(v)}
            if v["view_status"] == "ok":
                data.update(
                    {
                        "Air temperature": f"{v['air_C']:.1f} °C",
                        "Leaf temperature": f"{v['leaf_C']:.1f} °C",
                        "Relative humidity": f"{v['rh_pct']:.1f}%",
                        "Illuminance": f"{v['light_klx']:.1f} klx",
                        "Image reference": v["image_id"],
                    }
                )
            lines(data)
    _field_record(p, local_path)
    with st.container(border=True, key="deck"):
        head("Recorded moisture")
        pairs = [
            {
                "Captured (IST)": captured(x).astimezone(IST).replace(tzinfo=None),
                "Moisture (%)": x["moisture"] if x["quality"] == "ok" else None,
            }
            for x in reversed(p.probes)
        ]
        if len([r for r in pairs if r["Moisture (%)"] is not None]) >= 2:
            import pandas as pd

            st.scatter_chart(
                pd.DataFrame(pairs),
                x="Captured (IST)",
                y="Moisture (%)",
                height=246,
                color="#16765D",
            )
            st.caption("Each dot is a recorded sample. Missing readings are left blank.")
        else:
            st.caption("The chart appears after two valid measurements for this pot.")


def history(batch: Batch):
    with st.container(border=True):
        head("Event log", batch.name)
        a, b = st.columns(2)
        pot = a.selectbox("Plant", ["All plants", *PLANTS])
        kind = b.selectbox("Event type", ["All events", "Probe", "Visit"])
        records = tuple(
            e
            for e in batch.events
            if (pot == "All plants" or e["plant_id"] == pot)
            and (kind == "All events" or e["topic"].endswith(kind.lower()))
        )
        if not records:
            st.caption("No matching measurements in this view.")
            return
        st.dataframe(
            [
                {
                    "Captured · IST": time_text(e),
                    "Plant": e["plant_id"],
                    "Device": e["source_id"],
                    "Channel / visit": e.get("channel", e.get("visit_id")),
                    "Moisture (%)": e.get("moisture") if e.get("quality") == "ok" else None,
                    "Quality": e.get("quality", e.get("view_status")),
                    "Event ID": e["event_id"],
                }
                for e in records
            ],
            hide_index=True,
            width="stretch",
        )
        downloads(records)


def downloads(events: tuple[dict, ...] = ()):
    for col, kind in zip(st.columns(2), ("probe", "visit"), strict=True):
        if events and not any(e["topic"].endswith(kind) for e in events):
            continue
        label = f"Download {kind} CSV" if events else f"Blank {kind} CSV"
        col.download_button(
            label,
            csv_bytes(events, kind),
            f"patratwin-{kind}" + (".csv" if events else "-headers.csv"),
            "text/csv",
            width="stretch",
            on_click="ignore",
        )


def clear_file():
    st.session_state.pop("upload_batch", None)
    st.session_state.upload_key = st.session_state.get("upload_key", 0) + 1


def pipeline(batch: Batch, twins: list[Twin]):
    a, b = st.columns([1.08, 1])
    with a, st.container(border=True, key="channel"):
        head("Data pipeline", batch.name)
        lines(
            {
                "F01 · soil probes": "pt/v1/f01/probe",
                "R01 · robot visits": "pt/v1/r01/visit",
                "Probe freshness": "2 minutes",
                "Visit freshness": "10 minutes",
                "Actuator access": "Disabled",
            }
        )
        st.caption(
            "The collector validates device messages and records them in SQLite. The hosted app reads a bounded HTTPS feed."
        )
        st.link_button(
            "Open setup guide",
            "https://github.com/SLRICHRIS/PatraTwin/blob/main/docs/deployment.md",
            width="stretch",
        )
    with b, st.container(border=True, key="upload"):
        head("Review a field recording")
        st.caption(
            "Only upload measurements you can share with the hosting service. A file replaces the feed in this browser session only."
        )
        upload = st.file_uploader(
            "UTF-8 CSV or JSONL · up to 1 MiB",
            type=["csv", "jsonl"],
            max_upload_size=1,
            key="upload_" + str(st.session_state.get("upload_key", 0)),
        )
        if upload and st.button("Validate recording", type="primary"):
            try:
                checked = parse(
                    upload.getvalue(), upload.name.rsplit(".", 1)[-1].lower(), datetime.now(UTC)
                )
            except SourceError as exc:
                st.error(str(exc))
            else:
                st.session_state.upload_batch = checked
                st.rerun()
        if "upload_batch" in st.session_state:
            st.button("Clear recording", on_click=clear_file)
        downloads()
    if batch.counts:
        st.caption(
            "Batch validation  /  " + "   ·   ".join(f"{k} {v}" for k, v in batch.counts.items())
        )
    if batch.issues:
        with st.expander("Rejected or conflicting records", expanded=True):
            for issue in batch.issues:
                st.text(issue)
    with st.expander("Plant, probe and outlet assignments"):
        st.dataframe(
            [
                {
                    "Plant": p.plant,
                    "Position": f"Row {i // 3 + 1} · Column {i % 3 + 1}",
                    "Channel": p.channel,
                    "Mux": f"C{i}",
                    "Valve": p.valve,
                    "Calibration ID": f"CAL-{p.plant}-1",
                }
                for i, p in enumerate(twins)
            ],
            hide_index=True,
            width="stretch",
        )
