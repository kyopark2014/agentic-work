import types

import elicitation_flow as ef


def _interrupt(tool, iid="i1", key="k1"):
    return types.SimpleNamespace(
        id=iid,
        value={
            "type": "mcp_elicitation",
            "tool_name": tool,
            "requests": [
                {"key": key, "message": "Delete this event?", "mode": "form", "requested_schema": {}}
            ],
        },
    )


def _state(*its):
    return types.SimpleNamespace(interrupts=tuple(its))


def test_pending_ignores_other_interrupts():
    other = types.SimpleNamespace(id="x", value={"type": "something"})
    pending = ef.pending_from_state(_state(other, _interrupt("delete_event")))
    assert len(pending) == 1 and pending[0][0] == "i1"
    assert ef.pending_from_state(_state()) == []


def test_ui_event_has_tool_and_message():
    ev = ef.ui_event(ef.pending_from_state(_state(_interrupt("delete_event"))))
    assert ev["tool_name"] == "delete_event"
    assert ev["requests"][0]["message"] == "Delete this event?"
    assert ef.ui_event([]) is None


def test_only_delete_needs_the_user():
    delete = ef.pending_from_state(_state(_interrupt("delete_event")))
    respond = ef.pending_from_state(_state(_interrupt("respond_to_event")))
    assert not ef.all_auto_approvable(delete)
    assert ef.all_auto_approvable(respond)
    assert not ef.all_auto_approvable([])
    assert not ef.all_auto_approvable(
        ef.pending_from_state(_state(_interrupt("respond_to_event", "a"), _interrupt("delete_event", "b")))
    )


def test_resume_is_keyed_by_interrupt_id():
    pending = ef.pending_from_state(_state(_interrupt("delete_event")))
    assert ef.build_resume(pending, "accept") == {
        "i1": {"responses": {"k1": {"action": "accept"}}}
    }


def test_resume_without_interrupt_id_is_plain_value():
    pending = ef.pending_from_state(_state(_interrupt("delete_event", None)))
    assert ef.build_resume(pending, "accept") == {
        "responses": {"k1": {"action": "accept"}}
    }


def test_resume_multiple_is_keyed_by_interrupt_id():
    pending = ef.pending_from_state(
        _state(_interrupt("delete_event", "a", "k1"), _interrupt("delete_event", "b", "k2"))
    )
    out = ef.build_resume(pending, "decline")
    assert out == {
        "a": {"responses": {"k1": {"action": "decline"}}},
        "b": {"responses": {"k2": {"action": "decline"}}},
    }


def test_resume_rejects_unknown_action_and_drops_content_unless_accept():
    pending = ef.pending_from_state(_state(_interrupt("delete_event")))
    try:
        ef.build_resume(pending, "maybe")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")
    assert "content" not in ef.build_resume(pending, "decline", {"a": 1})["i1"]["responses"]["k1"]
