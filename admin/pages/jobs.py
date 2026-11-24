import streamlit as st

import api
import views

SOURCES = ["openlibrary", "wikidata", "local"]
KINDS_BY_SOURCE = {
    "openlibrary": ["ingest", "refresh"],
    "wikidata": ["ingest", "refresh"],
    "local": ["profile", "reindex", "link", "noop"],
}
WIKIDATA_TYPES = ["movie_tv", "book", "game", "album", "manga", "anime", "artist"]

st.title("Jobs")

st.subheader("Queue")
toggle_col, refresh_col = st.columns([3, 1], vertical_alignment="center")
auto = toggle_col.toggle("Auto-refresh every 5 s", value=False, key="auto_refresh")
if refresh_col.button("Refresh now", key="refresh_jobs"):
    st.rerun()


def render_overview() -> None:
    try:
        stats = api.call("GET", "/admin/stats")
    except api.ApiError as exc:
        st.error(str(exc))
        return

    c1, c2, c3 = st.columns(3)
    c1.metric("Indexed items", stats["indexed"])
    c2.metric("Profiles", stats["profiles"])
    c3.metric("Query logs", stats["query_logs"])
    table = views.item_status_table(stats["items"])
    if table:
        st.caption("Items by type and status")
        st.dataframe(table, width="stretch")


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


st.fragment(render_overview, run_every=5 if auto else None)()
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
f1, f2 = st.columns(2)
source = f1.selectbox("Source", SOURCES, key="job_source")
kind = f2.selectbox("Kind", KINDS_BY_SOURCE[source], key=f"job_kind_{source}")

params: dict[str, object] = {}
with st.form("new_job"):
    if kind == "ingest" and source == "wikidata":
        params["kind"] = st.selectbox(
            "Item type", WIKIDATA_TYPES, index=0, key="job_wikidata_type"
        )
        params["limit"] = st.number_input(
            "Maximum items",
            min_value=1,
            max_value=100000,
            value=5000,
            step=100,
            key="job_wd_limit",
        )
        if st.checkbox("Override minimum Wikipedia links", key="job_override_min_sitelinks"):
            params["min_sitelinks"] = st.number_input(
                "Minimum Wikipedia links",
                min_value=0,
                max_value=10000,
                value=5,
                step=1,
                key="job_min_sitelinks",
            )
    elif kind == "ingest":
        params["limit"] = st.number_input(
            "Maximum items",
            min_value=1,
            max_value=100000,
            value=5000,
            step=100,
            key="job_ol_limit",
        )
        params["page_size"] = st.number_input(
            "Items per page",
            min_value=1,
            max_value=1000,
            value=100,
            step=10,
            key="job_page_size",
        )
    elif kind == "refresh":
        if source == "wikidata":
            item_type = st.selectbox(
                "Item type", ["All types", *WIKIDATA_TYPES], key="job_refresh_type"
            )
            if item_type != "All types":
                params["kind"] = item_type
        limit = st.number_input(
            "Maximum items (0 = no limit)",
            min_value=0,
            max_value=100000,
            value=0,
            step=100,
            key=f"job_refresh_limit_{source}",
        )
        if limit:
            params["limit"] = limit
        if st.checkbox("Override refresh age", key=f"job_override_refresh_age_{source}"):
            params["older_than_days"] = st.number_input(
                "Refresh entries older than (days)",
                min_value=1,
                max_value=3650,
                value=180,
                step=30,
                key=f"job_refresh_age_{source}",
            )
    elif kind == "profile":
        params["limit"] = st.number_input(
            "Maximum items (0 = no limit)",
            min_value=0,
            max_value=100000,
            value=0,
            step=100,
            key="job_profile_limit",
        )
        if params["limit"] == 0:
            params.pop("limit")
    elif kind == "reindex":
        action = st.radio(
            "Reindex action",
            ["Pending items", "Force all items", "Update payloads only"],
            key="job_reindex_action",
        )
        if action == "Force all items":
            params["force"] = True
        elif action == "Update payloads only":
            params["payload_only"] = True
    elif kind == "noop":
        params["steps"] = st.number_input(
            "Steps",
            min_value=1,
            max_value=1000,
            value=3,
            step=1,
            key="job_noop_steps",
        )
        params["delay_s"] = st.number_input(
            "Delay between steps (seconds)",
            min_value=0.0,
            max_value=60.0,
            value=0.0,
            step=0.1,
            key="job_noop_delay",
        )

    if kind in ("ingest", "refresh"):
        disable_sync = st.checkbox(
            "Skip automatic vector payload sync after completion", value=False, key="job_disable_sync"
        )
        if disable_sync:
            params["sync_payload"] = False

    submitted = st.form_submit_button("Queue job")
if submitted:
    try:
        job = api.call(
            "POST",
            "/admin/jobs",
            json={"source": source, "kind": kind, "params": params},
        )
        st.success(f"Queued job {job['id']}: {kind} {source}")
    except api.ApiError as exc:
        st.error(str(exc))
