import streamlit as st

import api

MEDIA = ["", "book", "screen", "anime", "manga", "music", "game"]

st.title("Item inspector")

with st.form("item_search"):
    c1, c2 = st.columns([3, 1])
    query = c1.text_input("Title or item id", key="item_q")
    medium = c2.selectbox("Medium", MEDIA, key="item_medium")
    st.form_submit_button("Search")

try:
    results = api.call(
        "GET", "/admin/items", params={"q": query, "medium": medium or None, "limit": 25}
    )
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

if not results:
    st.info("No items found.")
    st.stop()

labels = {
    f"{r['id']}  {r['title']}  ({r['item_type']}, {r['year'] or 'n/a'}, {r['status']})": r["id"]
    for r in results
}
picked = st.selectbox("Item", list(labels), key="item_pick")

try:
    item = api.call("GET", f"/admin/items/{labels[picked]}")
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

head, cover = st.columns([4, 1])
with head:
    st.header(item["title"])
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Status", item["status"])
    m2.metric("Year", item["year"] or "n/a")
    pct = item["popularity_pct"]
    m3.metric("Popularity pct", "n/a" if pct is None else f"{pct:.3f}")
    m4.metric("Adaptation of", item["adaptation_of"] or "none")
    st.caption(
        f"id {item['id']}  |  {item['medium']} / {item['item_type']}  |  "
        f"wikidata {item['wikidata_qid'] or 'n/a'}  |  creators: {', '.join(item['creators']) or 'n/a'}"
    )
if item["cover_url"]:
    cover.image(item["cover_url"])

st.subheader("Synopsis")
st.write(item["synopsis"] or "No synopsis stored.")
st.subheader("Tags")
st.write(", ".join(str(t) for t in item["tags"]) or "none")

st.subheader("Profile")
if item["profile"]:
    p = item["profile"]
    st.write(f"Themes: {', '.join(p['themes']) or 'none'}")
    st.write(f"Moods: {', '.join(p['moods']) or 'none'}")
    st.caption(f"model {p['model']}  |  vocabulary v{p['vocab_version']}")
else:
    st.caption("No profile generated.")

st.subheader("Titles")
st.dataframe(item["titles"], width="stretch", hide_index=True)
st.subheader("Sources and licenses")
st.dataframe(item["sources"], width="stretch", hide_index=True)
