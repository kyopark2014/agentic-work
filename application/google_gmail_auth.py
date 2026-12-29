"""Gmail view of the shared per-user Google OAuth grant.

Gmail, Calendar and Drive share one consent and one token (``oauth_token_store``
provider ``google_workspace``); the flow lives in ``google_oauth``. This module keeps
the public function API used by the routes and runtime_mode. A connection made before
the shared grant (provider ``google_gmail``) keeps working for Gmail. The AgentCore
Runtime receives the short-lived access token via the invoke payload; it cannot read
the table or the secret.
"""

from __future__ import annotations

try:
    from application.google_oauth import GMAIL_SCOPES, GoogleProvider, SharedGoogleService
except ImportError:  # flat layout
    from google_oauth import GMAIL_SCOPES, GoogleProvider, SharedGoogleService  # type: ignore

GMAIL_SCOPE_STRING = " ".join(GMAIL_SCOPES)

PROVIDER = GoogleProvider(
    name="google_gmail",
    label="Gmail",
    scopes=GMAIL_SCOPES,
    selected_names=frozenset({"gmail", "google-gmail", "google gmail", "google_gmail"}),
)
oauth = SharedGoogleService(PROVIDER)

start = oauth.start
finish = oauth.finish


def save_access_token(user_id, access_token, **kwargs):
    """Store a browser-obtained token (fallback path) and return the status."""
    oauth.save_access_token(user_id, access_token, **kwargs)
    return oauth.status_for_user(user_id)


get_access_token = oauth.get_access_token
status_for_user = oauth.status_for_user
clear_token = oauth.clear_token
mcp_selected = oauth.mcp_selected
is_token_fresh = oauth.is_token_fresh
