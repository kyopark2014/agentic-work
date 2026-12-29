"""Google Drive view of the shared per-user Google OAuth grant.

Gmail, Calendar and Drive share one consent and one token (``oauth_token_store``
provider ``google_workspace``); the flow lives in ``google_oauth``. This module keeps
the public function API used by the routes and runtime_mode. A connection made before
the shared grant (provider ``google_drive``) keeps working for Google Drive. The AgentCore
Runtime receives the short-lived access token via the invoke payload; it cannot read
the table or the secret.
"""

from __future__ import annotations

try:
    from application.google_oauth import DRIVE_SCOPES, GoogleProvider, SharedGoogleService
except ImportError:  # flat layout
    from google_oauth import DRIVE_SCOPES, GoogleProvider, SharedGoogleService  # type: ignore

DRIVE_SCOPE_STRING = " ".join(DRIVE_SCOPES)

PROVIDER = GoogleProvider(
    name="google_drive",
    label="Google Drive",
    scopes=DRIVE_SCOPES,
    selected_names=frozenset({"gdrive", "drive", "google-drive", "google drive", "google_drive"}),
)
oauth = SharedGoogleService(PROVIDER)

start = oauth.start
finish = oauth.finish
get_access_token = oauth.get_access_token
status_for_user = oauth.status_for_user
clear_token = oauth.clear_token
mcp_selected = oauth.mcp_selected
is_token_fresh = oauth.is_token_fresh


def save_access_token(user_id, access_token, **kwargs):
    """Store a browser-obtained token (fallback path) and return the status."""
    oauth.save_access_token(user_id, access_token, **kwargs)
    return oauth.status_for_user(user_id)
