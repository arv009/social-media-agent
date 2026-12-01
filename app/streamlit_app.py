"""Arvin Marketing Pro · Social Media Agent

    streamlit run app/streamlit_app.py

Pages: Dashboard (live social stats), Review queue, Insights, Connections.
Left panel: the AI agent.
"""
import hmac
import os
import sys

import streamlit as st
import ui  # noqa: F401 - sets up import paths and .env

ui.refresh_secrets()  # pick up Secrets edited while the app is running


def _reload_changed_code() -> None:
    """After a deploy, Streamlit reruns the pages but keeps the old social_agent modules in memory (they're
    cached on the package), so new pages could call functions that don't exist yet. When any file in
    src/social_agent changed since it was loaded, drop the whole package (and the app modules that hold on to
    it) so everything is imported fresh, and stop the agent's background connectors so they restart."""
    src = ui.ROOT / "src" / "social_agent"
    fingerprint = max(f.stat().st_mtime for f in src.rglob("*.py"))
    pkg = sys.modules.get("social_agent")
    if pkg is not None and getattr(pkg, "_code_fingerprint", fingerprint) != fingerprint:
        runtime_mod = sys.modules.get("agent_runtime")
        if runtime_mod is not None:
            for rt in list(getattr(runtime_mod, "_runtimes", {}).values()):
                try:
                    rt.close()
                except Exception:  # noqa: BLE001 - shutting down anyway
                    pass
        for name in list(sys.modules):
            if name == "social_agent" or name.startswith("social_agent.") or name in (
                    "agent_runtime", "agent_panel", "learning"):
                del sys.modules[name]
    import social_agent
    social_agent._code_fingerprint = fingerprint


_reload_changed_code()

from social_agent import connections as cx  # noqa: E402

st.set_page_config(page_title="Social Media Agent · Arvin Marketing Pro", page_icon=":material/campaign:", layout="wide")


@st.cache_resource(show_spinner=False)
def _restore_saved_state() -> list[str]:
    """Once per app start: bring back Connect-button logins saved (encrypted) in the Google Sheet."""
    from social_agent import state_store
    return state_store.restore_missing()


_restore_saved_state()

# 1) Coming back from a Connect button: the service redirects here with ?code=...&state=...
#    Handled before the password check: it only works with the one-time state the app created.
params = st.query_params.to_dict()
if "state" in params and ("code" in params or "error" in params):
    try:
        _, message = cx.handle_callback(params)
        ui.flash(message + " You can close this tab and refresh the app's original tab, or keep working here.")
    except cx.ConnectError as e:
        ui.flash(str(e), "error")
    st.query_params.clear()

# 2) Optional password (strongly recommended on Streamlit Cloud: the app can post and spend API credits).
password = os.getenv("APP_PASSWORD")
if password and not st.session_state.get("authed"):
    st.title("Social Media Agent")
    entered = st.text_input("Password", type="password")
    if entered:
        if hmac.compare_digest(entered, password):
            st.session_state.authed = True
            st.rerun()
        st.error("Wrong password.")
    st.stop()

# 3) Pages and the agent panel.
pages = {
    "Workspace": [
        st.Page("views/dashboard.py", title="Dashboard", icon=":material/dashboard:", default=True),
        st.Page("views/review.py", title="Review queue", icon=":material/rate_review:"),
        st.Page("views/insights.py", title="Insights", icon=":material/insights:"),
    ],
    "Settings": [st.Page("views/connections.py", title="Connections", icon=":material/hub:")],
}
nav = st.navigation(pages)
with st.sidebar:
    st.markdown("**Arvin Marketing Pro**")

import agent_panel  # noqa: E402
from learning import auto_learn  # noqa: E402

auto_learn()  # once per app start: pull posts from Buffer and retrain in the background
agent_panel.render()
nav.run()
