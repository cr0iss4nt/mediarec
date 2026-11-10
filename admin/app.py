import streamlit as st

import api

st.set_page_config(page_title="Recommender admin", layout="wide")

if not api.TOKEN:
    st.sidebar.warning("ADMIN_TOKEN is not set; requests will be rejected.")
st.sidebar.caption(f"API: {api.BASE_URL}")

pages = [
    st.Page("pages/jobs.py", title="Jobs", default=True),
    st.Page("pages/debugger.py", title="Search debugger"),
    st.Page("pages/diagnostics.py", title="Diagnostics"),
    st.Page("pages/logs.py", title="Logs"),
    st.Page("pages/items.py", title="Item inspector"),
    st.Page("pages/profiles.py", title="Profile reviewer"),
]
st.navigation(pages).run()
