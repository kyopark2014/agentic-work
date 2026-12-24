import os

import utils


def test_ensure_dirs_touch_filesystem_once(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "SESSION_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "_ensured_dirs", set())

    a1 = utils.ensure_user_artifacts_dir("alice")
    s1 = utils.ensure_user_skills_dir("alice")
    assert os.path.isdir(a1) and os.path.isdir(s1)

    # Second round (what skill.py does after langgraph_agent.py) must not touch the filesystem.
    def boom(*args, **kwargs):
        raise AssertionError("makedirs called again for an ensured directory")

    monkeypatch.setattr(utils.os, "makedirs", boom)
    assert utils.ensure_user_artifacts_dir("alice") == a1
    assert utils.ensure_user_skills_dir("alice") == s1


def test_ensure_dirs_are_per_user(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "SESSION_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "_ensured_dirs", set())
    a = utils.ensure_user_artifacts_dir("alice")
    b = utils.ensure_user_artifacts_dir("bob")
    assert a != b and os.path.isdir(a) and os.path.isdir(b)
