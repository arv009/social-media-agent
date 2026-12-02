"""Insights: what the ML model learned from past post results, and keeping it learning."""
import pandas as pd
import streamlit as st
from learning import auto_learn
from ui import ROOT, flash, pname, show_flash

from social_agent import buffer_api, linkedin_export, training
from social_agent import model as m
from social_agent.features import TARGET, build_features


@st.cache_data(ttl=120)
def load_frame(version) -> tuple[pd.DataFrame, str, dict]:
    raw = training.load_posts()
    df, mode = training.training_frame(raw)
    return build_features(df), mode, training.data_counts(raw)


st.title("Insights")
st.caption("Patterns from past post results. The agent reads the same insights before writing.")
show_flash()

# ---------- learning status ----------
with st.container(border=True):
    st.markdown("#### Learning from your results")
    bg = auto_learn()
    meta = training.status()
    counts = training.data_counts()
    c = st.columns(4)
    c[0].metric("Your real posts", counts["real"], help="Published posts pulled from Buffer (or saved from the Dashboard)")
    c[1].metric("Sample posts", counts["sample"] if counts["real"] < training.MIN_REAL else 0,
                help=f"Example data used until you have {training.MIN_REAL} real posts")
    if meta:
        short = {"Gradient Boosting": "Boosting", "Random Forest": "Forest", "Ridge (linear)": "Linear"}
        c[2].metric("Model", short.get(meta["best_model"], meta["best_model"]),
                    help=f"{meta['best_model']}, trained {meta['trained_at']} on {meta['rows_used']} posts")
        c[3].metric("Ranking quality", f"{meta['metrics'].get('Spearman', 0):.2f}",
                    f"{meta['metrics'].get('Spearman', 0) - meta['baseline'].get('Spearman', 0):+.2f} vs baseline",
                    help="How well the model orders posts from weaker to stronger (1.0 = perfect)")
    if counts["real"] < training.MIN_REAL:
        st.warning(f"The model and insights still use **sample (example) data**: {counts['real']} real posts so far, "
                   f"{training.MIN_REAL} needed. They switch to your real results automatically after that.")
    else:
        st.success(f"Learning from your {counts['real']} real posts only.")
    if bg["state"] == "running":
        st.caption("Pulling your latest posts from Buffer and retraining in the background…")
    elif bg["state"] == "error":
        st.caption(f"Automatic update on start failed: {bg['error']}")
    elif bg["state"] == "done" and bg["result"]:
        st.caption(f"Updated on start: {bg['result'].get('pulled_from_buffer', 0)} posts from Buffer.")
    b1, b2, _ = st.columns([1.4, 1, 2])
    if b1.button("Sync from Buffer & retrain", type="primary", disabled=not buffer_api.configured(),
                 use_container_width=True):
        with st.spinner("Pulling posts from Buffer and retraining…"):
            try:
                result = training.sync_and_retrain()
                flash(f"Pulled {result['pulled_from_buffer']} posts from Buffer and retrained ({result['mode']} data).")
            except (buffer_api.BufferError, ValueError) as e:
                flash(f"Couldn't update: {e}", "error")
        load_frame.clear()
        st.rerun()
    if b2.button("Retrain only", use_container_width=True):
        with st.spinner("Retraining…"):
            try:
                result = training.retrain()
                flash(f"Retrained on {result['rows_used']} posts ({result['mode']} data). Best: {result['best_model']}.")
            except ValueError as e:
                flash(f"Couldn't retrain: {e}", "error")
        load_frame.clear()
        st.rerun()
    with st.expander("Add LinkedIn analytics exports (.xlsx)"):
        st.caption("In LinkedIn: Analytics > Content or Followers > Export. Upload the Post performance and/or "
                   "Aggregate analytics files. Posts are added to the training data; follower totals go to the "
                   "Dashboard history; audience demographics are given to the agent. Exports have no captions "
                   "or posting times, so these posts teach media type, day and results, not wording or hour.")
        files = st.file_uploader("LinkedIn exports", type=["xlsx"], accept_multiple_files=True,
                                 key="li_exports", label_visibility="collapsed")
        if st.button("Import and retrain", type="primary", disabled=not files):
            with st.spinner("Importing and retraining…"):
                try:
                    res = linkedin_export.import_files([(f.name, f.getvalue()) for f in files])
                    parts = [f"{res['posts_in_files']} posts ({res['posts_total']} LinkedIn posts saved in total)"]
                    if res["followers"]:
                        parts.append(f"followers {res['followers']:,} ({res['follower_days']} days of history)")
                    if res["audience_rows"]:
                        parts.append(f"{res['audience_rows']} audience details")
                    msg = "Imported " + ", ".join(parts) + "."
                    try:
                        meta = training.retrain()
                        msg += f" Retrained on {meta['rows_used']} posts ({meta['mode']} data)."
                    except ValueError as e:
                        msg += f" Not retrained yet: {e}"
                    flash(msg)
                except linkedin_export.ImportError_ as e:
                    flash(f"Couldn't import: {e}", "error")
            load_frame.clear()
            st.rerun()
        st.caption(f"Saved LinkedIn posts from exports: {len(linkedin_export.imported_posts())}")
    if training.COMPARISON_CSV.exists():
        with st.expander("Model comparison (latest training)"):
            st.dataframe(pd.read_csv(training.COMPARISON_CSV, index_col=0).round(3), use_container_width=True)

# ---------- patterns ----------
path = training.POSTS_CSV if training.POSTS_CSV.exists() else training.SAMPLE_CSV
version = (path.stat().st_mtime if path.exists() else 0, len(linkedin_export.imported_posts()))
df, mode, counts = load_frame(version)
if df.empty:
    st.info("No performance data yet.")
    st.stop()
cols = st.columns(max(df["platform"].nunique(), 1))
for col, (platform, g) in zip(cols, df.groupby("platform")):
    col.metric(pname(platform), f"{g[TARGET].mean():.2%}", help=f"Average engagement rate over {len(g)} posts")
left, right = st.columns(2)
with left:
    st.markdown("**Engagement rate by media type**")
    st.bar_chart(df.pivot_table(index="media_type", columns="platform", values=TARGET, aggfunc="mean")
                 .rename(columns=pname), stack=False)
with right:
    st.markdown("**Engagement rate by topic**")
    st.bar_chart(df.pivot_table(index="topic", columns="platform", values=TARGET, aggfunc="mean")
                 .rename(columns=pname), stack=False)
st.markdown("**What the agent is told before writing**")
prompt = m.insights_to_prompt(m.generate_insights(df), note=training.insights_note(mode, counts))
who = linkedin_export.audience_summary()
st.code(prompt + (f"\n\nWho the audience is (from LinkedIn analytics):\n{who}" if who else ""), language=None)
