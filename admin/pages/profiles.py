import streamlit as st

import api
import views

MEDIA = ["", "book", "screen", "anime", "manga", "music", "game"]
PAGE_SIZE = 10

st.title("Profile reviewer")

c1, c2 = st.columns([1, 1])
medium = c1.selectbox("Medium", MEDIA, key="prof_medium")
page = c2.number_input("Page", min_value=1, value=1, step=1, key="prof_page")

try:
    data = api.call(
        "GET",
        "/admin/profiles",
        params={
            "medium": medium or None,
            "offset": (int(page) - 1) * PAGE_SIZE,
            "limit": PAGE_SIZE,
        },
    )
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

pages = max(1, -(-data["total"] // PAGE_SIZE))
st.caption(f"{data['total']} profiled items, page {int(page)} of {pages}")
if not data["rows"]:
    st.info("No profiles on this page.")
    st.stop()

themes = views.theme_counts(data["rows"], "themes")
if themes:
    st.caption("Theme frequency on this page")
    st.bar_chart(themes)

for row in data["rows"]:
    with st.container(border=True):
        left, right = st.columns([3, 2])
        left.subheader(f"{row['title']}  ({row['medium']}, id {row['id']})")
        left.write(row["synopsis"] or "No synopsis.")
        right.write("Themes: " + (", ".join(row["themes"]) or "none"))
        right.write("Moods: " + (", ".join(row["moods"]) or "none"))
        right.caption(f"model {row['model']}  |  vocabulary v{row['vocab_version']}")
