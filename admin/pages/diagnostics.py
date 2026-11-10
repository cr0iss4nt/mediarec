import streamlit as st

import api
import views

st.title("Diagnostics")
st.caption(
    "Checks Postgres, Qdrant, Ollama models, OpenRouter, the vocabulary, the catalog and recent jobs. "
    "The same checks run when the API starts and via `recommender doctor`."
)
deep = st.checkbox("Deep check (runs a real embedding call)", value=False, key="diag_deep")

try:
    checks = api.call("GET", "/admin/diagnostics", params={"deep": deep})
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

counts = views.check_counts(checks)
c1, c2, c3 = st.columns(3)
c1.metric("OK", counts["ok"])
c2.metric("Warnings", counts["warn"])
c3.metric("Failures", counts["fail"])

for check in sorted(checks, key=lambda c: {"fail": 0, "warn": 1, "ok": 2}[c["status"]]):
    text = f"{check['name']}: {check['detail']}"
    if check["status"] == "fail":
        st.error(text)
    elif check["status"] == "warn":
        st.warning(text)
    else:
        st.success(text)
