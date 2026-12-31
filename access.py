"""Google OIDC authorization. Never trust a browser-supplied email."""
import time
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

DISCOVERY = "https://accounts.google.com/.well-known/openid-configuration"
CLOUD_CALLBACK = "https://eposteck-makebid.streamlit.app/oauth2callback"


def configured():
    try:
        auth = st.secrets.get("auth", {})
    except StreamlitSecretNotFoundError:
        return False
    return (bool(st.secrets.get("private",{}).get("owner"))
            and bool(st.secrets.get("private",{}).get("freight_json"))
            and auth.get("server_metadata_url") == DISCOVERY
            and auth.get("redirect_uri") == CLOUD_CALLBACK
            and auth.get("client_id", "").endswith(".apps.googleusercontent.com")
            and bool(auth.get("client_secret"))
            and len(auth.get("cookie_secret", "")) >= 32)


def allowed(user):
    return (user.get("is_logged_in") is True
            and user.get("iss") in ("accounts.google.com", "https://accounts.google.com")
            and user.get("email_verified") is True
            and str(user.get("email")).lower() == st.secrets["private"]["owner"].lower()
            and isinstance(user.get("exp"), (int, float))
            and user["exp"] > time.time())


def require_owner():
    ready = configured()
    claims = st.user.to_dict() if ready else {}
    if ready and allowed(claims):
        if st.sidebar.button("Sign out",key="logout"):
            st.logout()
            st.stop()
        return
    with st.container(horizontal_alignment="center"):
        st.space("large")
        with st.container(width=460,border=True):
            st.caption("POSTECK   /   PRIVATE WORKSPACE")
            code = st.query_params.get("code", "")
            is_request = bool(st.query_params.get("approval")) and len(code) == 5 and code.isascii() and code.isdigit()
            st.title(f"Price request · Project {code}" if is_request else "MakeBid")
            if is_request:
                if code == "00000":
                    st.info("PRIVATE TEST · Synthetic project only.")
                st.write("Sign in with your authorized Google account. If sign-in returns you to the MakeBid home screen, reopen the original request link to edit and approve this project.")
            else:
                st.write("Sign in with the authorized Google account to open the proposal engine.")
            if not ready:
                st.info("Google sign-in setup is pending. Project data is locked.")
                st.button("Sign in with Google",disabled=True,width="stretch")
            elif claims.get("is_logged_in"):
                st.error("Access denied or session expired.")
                if st.button("Sign out and switch accounts"):
                    st.logout()
            elif st.button("Sign in with Google",type="primary",width="stretch"):
                st.login()
    st.stop()
