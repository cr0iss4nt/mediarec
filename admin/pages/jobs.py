import streamlit as st

import api
import views

SOURCES = ["openlibrary", "wikidata", "local"]
KINDS = ["ingest", "profile", "reindex", "refresh", "link", "noop"]
KIND_HELP = (
    'wikidata ingest: {"kind": "movie_tv|book|game|album|manga|anime|artist", "limit": 5000}; '
    'openlibrary ingest: {"limit": 5000}; reindex: {"force": true} or {"payload_only": true}; '
    'profile: {"limit": 100}'
)

st.title("Jobs")

try:
    stats = api.call("GET", "/admin/stats")
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

c1, c2, c3 = st.columns(3)
c1.metric("Indexed items", stats["indexed"])
c2.metric("Profiles", stats["profiles"])
c3.metric("Query logs", stats["query_logs"])
table = views.item_status_table(stats["items"])
if table:
    st.caption("Items by type and status")
    st.dataframe(table, width="stretch")

st.subheader("Queue")
auto = st.toggle("Auto-refresh every 5 s", value=False, key="auto_refresh")


def render_jobs() -> None:
    try:
        jobs = api.call("GET", "/admin/jobs", params={"limit": 50})
    except api.ApiError as exc:
        st.error(str(exc))
        return
    if not jobs:
        st.info("No jobs yet.")
        return
    st.dataframe(views.job_rows(jobs), width="stretch", hide_index=True)
    failed = [j for j in jobs if j["error"]]
    if failed:
        with st.expander(f"Errors ({len(failed)})"):
            for j in failed:
                st.text(f"#{j['id']} {j['kind']}:{j['source']}")
                st.code(j["error"], language="text")
    active = views.active_job_ids(jobs)
    if active:
        col_a, col_b = st.columns([3, 1])
        target = col_a.selectbox("Cancel job", active, key="cancel_id")
        if col_b.button("Cancel", key="cancel_btn"):
            try:
                api.call("POST", f"/admin/jobs/{target}/cancel")
                st.success(f"Cancel requested for job {target}")
            except api.ApiError as exc:
                st.error(str(exc))


st.fragment(render_jobs, run_every=5 if auto else None)()

with st.expander("Stored log records for a job"):
    job_input = st.text_input("Job id", key="job_log_id")
    if job_input.strip().isdigit():
        try:
            records = api.call(
                "GET",
                "/admin/logs",
                params={"job_id": int(job_input), "level": "DEBUG", "limit": 300},
            )
        except api.ApiError as exc:
            st.error(str(exc))
            records = []
        if records:
            st.dataframe(views.log_rows(records), width="stretch", hide_index=True)
        else:
            st.caption("No stored records for this job (only levels at or above LOG_DB_LEVEL).")

st.subheader("New job")
with st.form("new_job"):
    f1, f2 = st.columns(2)
    source = f1.selectbox("Source", SOURCES, key="job_source")
    kind = f2.selectbox("Kind", KINDS, key="job_kind")
    params_text = st.text_area("Params (JSON)", value="{}", key="job_params", help=KIND_HELP)
    submitted = st.form_submit_button("Queue job")
if submitted:
    try:
        job = api.call(
            "POST",
            "/admin/jobs",
            json={"source": source, "kind": kind, "params": views.parse_params(params_text)},
        )
        st.success(f"Queued job {job['id']}: {kind} {source}")
    except (ValueError, api.ApiError) as exc:
        st.error(str(exc))
