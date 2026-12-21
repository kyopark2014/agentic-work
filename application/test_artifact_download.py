"""Artifact download resolves the session-mount key and returns a presigned URL."""

from application.api.routes_artifacts import _normalize_artifact_rest
from application.agentcore_runtime import workspace_session_id


def test_normalize_session_mount_artifact_path():
    user_id = "kyopark2014@gmail.com"
    sid = workspace_session_id(user_id)
    rest = _normalize_artifact_rest(
        f"users/{sid}/{user_id}/artifacts/aws-ops-agent.pptx",
        user_id,
    )
    assert rest == "aws-ops-agent.pptx"


def test_normalize_published_artifact_path():
    rest = _normalize_artifact_rest(
        "kyopark2014@gmail.com/artifacts/reports/deck.pptx",
        "kyopark2014@gmail.com",
    )
    assert rest == "reports/deck.pptx"
