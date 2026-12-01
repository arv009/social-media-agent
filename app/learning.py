"""Background learning: when the app starts (also after Streamlit wakes it from sleep), pull published posts
from Buffer and retrain the model, without slowing down the page."""
import threading
import traceback

import streamlit as st

from social_agent import buffer_api, training


@st.cache_resource(show_spinner=False)
def auto_learn() -> dict:
    """Runs once per app process. Returns a dict the pages can read: state, result, error."""
    state = {"state": "skipped" if not buffer_api.configured() else "running", "result": None, "error": None}
    if state["state"] == "skipped":
        return state

    def work():
        try:
            state["result"] = training.sync_and_retrain()
            state["state"] = "done"
        except Exception as e:  # noqa: BLE001 - shown on the Insights page
            state["error"] = f"{type(e).__name__}: {e}"
            state["state"] = "error"
            traceback.print_exc()

    threading.Thread(target=work, daemon=True, name="auto-learn").start()
    return state
