import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

API = os.getenv("ANALYST_API_URL", "").rstrip("/")
st.set_page_config(page_title="Agentic AI Data Analyst", layout="wide")
st.title("Agentic AI Data Analyst")
st.caption("Upload a dataset, ask a question, and inspect the SQL and validation behind the result.")


async def call_local(method, route, **kwargs):
    from analyst.api import app

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://analyst.local") as client:
        return await client.request(method, route, **kwargs)


def call(method, route, **kwargs):
    try:
        if API:
            response = requests.request(method, API + route, timeout=(5, 65), **kwargs)
        else:
            response = asyncio.run(call_local(method, route, **kwargs))
    except (requests.RequestException, httpx.RequestError):
        st.error("Could not reach the data API. Check that the configured API server is running.")
        return None
    try:
        payload = response.json()
    except ValueError:
        st.error(f"The data API returned an unexpected response (HTTP {response.status_code}).")
        return None
    if not 200 <= response.status_code < 300:
        detail = payload.get("detail") if isinstance(payload, dict) else None
        st.error(detail if isinstance(detail, str) else "The API could not process this request.")
        return None
    return payload


def accept(profile, label):
    if profile is not None:
        st.session_state.profile = profile
        st.session_state.source = label
        st.session_state.pop("answer", None)
        st.session_state.pop("clarification", None)


with st.sidebar:
    st.header("Dataset")
    if st.button("Load synthetic retail demo"):
        accept(call("POST", "/demo"), "Synthetic retail demo")
    uploads = st.file_uploader("Upload files", type=["csv", "xlsx", "sqlite", "sqlite3", "db"],
                               accept_multiple_files=True)
    choices = []
    ready = bool(uploads)
    for index, upload in enumerate(uploads):
        if Path(upload.name).suffix.lower() == ".csv":
            choices.append([])
            continue
        content = upload.getvalue()
        signature = hashlib.sha256(content).hexdigest()
        cache = st.session_state.setdefault("file_members", {})
        if signature not in cache:
            result = call("POST", "/file-members", files={"file": (upload.name, content)})
            if result is not None:
                cache[signature] = result["members"]
        selected = st.multiselect(f"Sheets or tables in {upload.name}", cache.get(signature, []),
                                  key=f"members-{index}-{signature}")
        choices.append(selected)
        ready = ready and bool(selected)
    if st.button("Import dataset", disabled=not ready, type="primary"):
        files = [("files", (upload.name, upload.getvalue())) for upload in uploads]
        accept(call("POST", "/datasets", files=files, data={"selections": json.dumps(choices)}),
               ", ".join(upload.name for upload in uploads))

profile = st.session_state.get("profile")
if profile is None:
    st.info("Load the synthetic retail demo or upload CSV, Excel, or SQLite files to start.")
    st.stop()

st.caption(st.session_state.source)
endpoint = "/datasets/" + profile["dataset_id"]
tables = profile["tables"]
analysis_tab, profile_tab, anomaly_tab = st.tabs(["Ask", "Data profile", "Anomalies"])

with analysis_tab:
    if st.session_state.source == "Synthetic retail demo":
        st.caption("Try “Which category had the highest total sales last quarter?”, “Monthly total sales”, or “Best customers”.")
    confirmed = []
    if len(tables) >= 2:
        with st.expander("Confirm a join relationship"):
            st.caption("Choose the source grain and a unique lookup key. Validation checks whether the join would duplicate source rows.")
            source_table = st.selectbox("Source table", list(tables))
            lookup_table = st.selectbox("Lookup table", [name for name in tables if name != source_table])
            source_key = st.selectbox("Source key", list(tables[source_table]["columns"]))
            lookup_key = st.selectbox("Lookup key", list(tables[lookup_table]["columns"]))
            if st.checkbox("Use this key mapping for the question"):
                confirmed = [[source_table, source_key, lookup_table, lookup_key]]
    with st.form("ask"):
        question = st.text_input("Question", max_chars=2000)
        sent = st.form_submit_button("Analyze", type="primary")
    pending = st.session_state.get("clarification")
    if pending:
        st.info(pending["message"])
        with st.form("clarify"):
            clarification = st.text_input("Clarification", max_chars=900)
            clarified = st.form_submit_button("Continue analysis")
        if clarified and clarification.strip():
            question = pending["question"] + " Clarification: " + clarification.strip()
            sent = True
    if sent and question.strip():
        with st.spinner("Analyzing the dataset…"):
            result = call("POST", endpoint + "/ask", json={"question": question, "confirmed_links": confirmed})
        if result is not None:
            st.session_state.answer = result
            st.session_state.pop("clarification", None)
            if result["status"] == "clarify":
                st.session_state.clarification = {"question": question, "message": result["message"]}
                st.rerun()
            if pending:
                st.rerun()
    answer = st.session_state.get("answer")
    if answer and answer["status"] == "answer":
        st.subheader("Answer")
        st.write(answer["message"])
        result = answer["result"]
        st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]), hide_index=True)
        if answer.get("chart"):
            st.plotly_chart(go.Figure(answer["chart"]), width="stretch")
        with st.expander("SQL and parameters"):
            st.code(answer["sql"], language="sql")
            if answer["parameters"]:
                st.json(answer["parameters"])
        with st.expander("Applied logic and validation"):
            st.json(answer["applied"])
            for check in answer["checks"]:
                st.write("• " + check)
            if answer["validation_feedback"]:
                st.caption("Retry reason")
                st.write(answer["validation_feedback"])
            st.caption(answer["uncertainty"])
    elif answer and answer["status"] != "clarify":
        st.warning(answer["message"])

with profile_tab:
    selected = st.selectbox("Table", list(tables), key="profile-table")
    info = tables[selected]
    first, second, third = st.columns(3)
    first.metric("Rows", f"{info['rows']:,}")
    second.metric("Columns", len(info["columns"]))
    third.metric("Duplicate rows", f"{info['duplicate_rows']:,}")
    st.dataframe(pd.DataFrame(info["preview"], columns=list(info["columns"])), hide_index=True)
    st.dataframe(pd.DataFrame.from_dict(info["columns"], orient="index"), width="stretch")
    if profile["links"]:
        st.caption("Suggested join keys")
        st.dataframe(pd.DataFrame(profile["links"], columns=["Source", "Source key", "Lookup", "Lookup key"]),
                     hide_index=True)

with anomaly_tab:
    st.caption("Flags show unusual values within their comparison group using Tukey’s 1.5×IQR fences.")
    table = st.selectbox("Table", list(tables), key="anomaly-table")
    columns = tables[table]["columns"]
    numeric = [name for name, info in columns.items() if info["type"] == "number"]
    if not numeric:
        st.info("Select a table with a numeric column.")
    else:
        field = st.selectbox("Numeric column", numeric)
        group = st.selectbox("Comparison column", [None, *columns],
                             format_func=lambda value: value if value is not None else "All rows")
        minimum = st.number_input("Minimum group size", 4, 1000, 8)
        if st.button("Find unusual observations"):
            result = call("POST", endpoint + "/anomalies",
                          json=dict(table=table, field=field, group=group, minimum=minimum))
            if result:
                st.write(f"{result['flag_count']:,} flags across {result['non_null_sample']:,} non-null values. "
                         f"{result['skipped_small_groups']:,} groups had too few observations.")
                if result["flags"]:
                    st.dataframe(pd.DataFrame(result["flags"]), hide_index=True)
                    if result["flag_count"] > len(result["flags"]):
                        st.caption("Showing the first 500 flags.")

