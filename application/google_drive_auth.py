"""Per-user Google Drive OAuth tokens for the Drive MCP.

The flow itself (authorization code + PKCE, refresh tokens) lives in ``google_oauth``;
this module supplies the Drive provider settings and keeps the public function API used
by the routes and runtime_mode. Tokens are stored in the DynamoDB table of
``oauth_token_store`` (provider ``google_drive``, the same key the browser-token
connection used, so existing connections keep working). The AgentCore Runtime receives
the short-lived access token via the invoke payload; it cannot read the table or secret.
"""

from __future__ import annotations

try:
    from application.google_oauth import GoogleOAuth, GoogleProvider
except ImportError:  # flat layout
    from google_oauth import GoogleOAuth, GoogleProvider  # type: ignore

DRIVE_SCOPES = (
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
)
DRIVE_SCOPE_STRING = " ".join(DRIVE_SCOPES)

PROVIDER = GoogleProvider(
    name="google_drive",
    label="Google Drive",
    scopes=DRIVE_SCOPES,
    selected_names=frozenset({"gdrive", "drive", "google-drive", "google drive", "google_drive"}),
)
oauth = GoogleOAuth(PROVIDER)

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
