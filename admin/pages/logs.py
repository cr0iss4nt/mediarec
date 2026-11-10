import streamlit as st

import api
import views

st.title("Logs")
st.caption(
    "Records stored from the API, the worker and the CLI. Only levels at or above LOG_DB_LEVEL "
    "(WARNING by default) are stored; the full stream is in the container output."
)

c1, c2, c3, c4, c5 = st.columns([1, 2, 1, 2, 1])
level = c1.selectbox("Min level", views.LOG_LEVELS, index=2, key="log_level")
trace = c2.text_input("Trace id", key="log_trace")
job = c3.text_input("Job id", key="log_job")
logger = c4.text_input("Logger prefix", key="log_logger")
process = c5.selectbox("Process", ["", "api", "worker", "cli"], key="log_process")

params = {"level": level, "limit": 300}
if trace.strip():
    params["trace_id"] = trace.strip()
if job.strip().isdigit():
    params["job_id"] = int(job)
if logger.strip():
    params["logger"] = logger.strip()
if process:
    params["process"] = process

try:
    logs = api.call("GET", "/admin/logs", params=params)
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

st.caption(f"{len(logs)} records, newest first")
if not logs:
    st.info("No records match. Raise LOG_DB_LEVEL to INFO to store more.")
    st.stop()

st.dataframe(views.log_rows(logs), width="stretch", hide_index=True)
with_tb = views.logs_with_traceback(logs)
if with_tb:
    st.subheader(f"Tracebacks ({len(with_tb)})")
    for entry in with_tb[:20]:
        with st.expander(f"{entry['ts'][:19]}  {entry['logger']}  {entry['message'][:90]}"):
            st.code(entry["exc_text"], language="text")
