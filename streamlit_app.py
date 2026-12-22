"""PatraTwin • public read-only greenhouse monitor."""

import os
from datetime import UTC, datetime

import streamlit as st

from patratwin import ui
from patratwin.sources import read_source
from patratwin.twins import IST, project

st.set_page_config(
    page_title="PatraTwin · Greenhouse",
    page_icon="🌱",
    layout="wide",
    initial_sidebar_state="collapsed",
)


def setting(key: str) -> str:
    value = os.environ.get(key)
    if value is not None:
        return value
    try:
        return str(st.secrets.get(key, ""))
    except FileNotFoundError:
        return ""


@st.fragment(run_every="30s")
def dashboard():
    page = st.segmented_control(
        "Workspace",
        ["Greenhouse", "Record", "History", "Pipeline"],
        selection_mode="single",
        default="Greenhouse",
        required=True,
        label_visibility="collapsed",
        key="page",
        width="stretch",
    )
    batch = st.session_state.get("upload_batch")
    if batch is None:
        batch = read_source(
            setting("PATRA_FEED_URL"), setting("PATRA_FEED_TOKEN"), os.getenv("PATRA_DB", "")
        )
    now = datetime.now(UTC)
    twins = project(batch, now)
    mode = "No source connected" if batch.name == "Unconnected" else batch.name
    if batch.error:
        st.warning(batch.error)
    elif batch.issues and page != "Pipeline":
        st.warning("Some events were rejected. Review validation details in Pipeline.")
    st.html(
        f'<div class="pt-kicker"><b>{mode} &nbsp; / &nbsp; Read-only</b><span>Checked {now.astimezone(IST):%d %b %Y · %H:%M:%S} IST</span></div>'
    )
    if page == "Greenhouse":
        ui.greenhouse(twins, batch)
    elif page == "Record":
        ui.record(twins)
    elif page == "History":
        ui.history(batch)
    else:
        ui.pipeline(batch, twins)
    st.html(
        '<div class="pt-foot">PatraTwin &nbsp; / &nbsp; Field telemetry &nbsp; · &nbsp; Refreshes every 30 seconds &nbsp; · &nbsp; No actuator access</div>'
    )


ui.header()
dashboard()
