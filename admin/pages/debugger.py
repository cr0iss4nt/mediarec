import streamlit as st

import api
import views

st.title("Search debugger")


def render_log(log: dict, events: list[dict] | None = None) -> None:
    output = log.get("output") or {}
    terminal = events[-1]["event"] if events else ("error" if "error" in output else "logged")
    st.caption(f"trace {log['trace_id']}  |  {terminal}")

    timings = log.get("timings") or {}
    if timings:
        st.subheader("Timings (s)")
        st.bar_chart(timings)

    if events:
        st.subheader("Events")
        st.dataframe(views.event_rows(events), width="stretch", hide_index=True)

    left, right = st.columns(2)
    with left:
        st.subheader("Parsed")
        st.json(log.get("parsed") or {})
    with right:
        st.subheader("Resolution")
        rows = views.resolved_rows(log.get("resolved"))
        if rows:
            st.dataframe(rows, width="stretch", hide_index=True)
        else:
            st.caption("nothing resolved")

    candidates = log.get("candidates") or {}
    if candidates:
        st.subheader("Candidates after diversification")
        chosen = views.chosen_ids(output)
        tabs = st.tabs(list(candidates))
        for tab, medium in zip(tabs, candidates, strict=True):
            with tab:
                st.dataframe(
                    views.candidate_rows(candidates[medium], chosen),
                    width="stretch",
                    hide_index=True,
                )

    st.subheader("Output")
    if "items" in output:
        st.dataframe(views.output_rows(output), width="stretch", hide_index=True)
        if output.get("unresolved"):
            st.write("Unresolved", output["unresolved"])
        if output.get("looked_up"):
            st.write("Looked up", output["looked_up"])
    else:
        st.json(output)

    st.subheader("Token usage")
    st.json(log.get("token_usage") or {})

    with st.expander("Stored log records for this trace"):
        try:
            records = api.call(
                "GET",
                "/admin/logs",
                params={"level": "DEBUG", "trace_id": log["trace_id"], "limit": 200},
            )
        except api.ApiError as exc:
            st.error(str(exc))
            records = []
        if records:
            st.dataframe(views.log_rows(records), width="stretch", hide_index=True)
        else:
            st.caption(
                "No records stored for this trace. Only levels at or above LOG_DB_LEVEL are kept; "
                "search the container output for the trace id."
            )


run_tab, past_tab = st.tabs(["Run query", "Past queries"])

with run_tab:
    message = st.text_area(
        "Message", key="dbg_message", placeholder="I read Flowers for Algernon, recommend movies"
    )
    if st.button("Run", key="dbg_run", disabled=not message.strip()):
        with st.spinner("Running the pipeline"):
            try:
                st.session_state["trace"] = api.call(
                    "POST", "/admin/debug/recommend", json={"message": message, "history": []}
                )
            except api.ApiError as exc:
                st.session_state.pop("trace", None)
                st.error(str(exc))
    trace = st.session_state.get("trace")
    if trace and trace.get("log"):
        render_log(trace["log"], trace["events"])
    elif trace:
        st.warning("The run finished without a stored log.")
        st.json(trace["events"])

with past_tab:
    try:
        logs = api.call("GET", "/admin/query-logs", params={"limit": 50})
    except api.ApiError as exc:
        st.error(str(exc))
        logs = []
    if not logs:
        st.info("No logged queries yet.")
    else:
        by_label = {views.log_label(entry): entry for entry in logs}
        picked = st.selectbox("Query", list(by_label), key="past_pick")
        render_log(by_label[picked])
