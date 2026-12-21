"""Allowlist loads from DynamoDB and seeds once from allowlist.json."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException


class AllowListTests(unittest.TestCase):
    def setUp(self):
        from application import allow_list

        self.allow_list = allow_list
        allow_list.load_allowed_ids.cache_clear()

    def tearDown(self):
        self.allow_list.load_allowed_ids.cache_clear()

    def test_dynamodb_ids_are_used(self):
        with patch("application.task_store.get_allowlist_ids", return_value=["Alice@Example.com"]):
            self.assertEqual(
                self.allow_list.require_allowed_user("alice@example.com"),
                "alice@example.com",
            )
            self.assertFalse(self.allow_list.is_allowed_user("mallory@evil.com"))

    def test_seeds_dynamodb_from_json_once(self):
        stored: dict[str, list[str] | None] = {"ids": None}

        def get_ids():
            return stored["ids"]

        def put_ids(ids, create_only=False):
            if create_only and stored["ids"] is not None:
                from botocore.exceptions import ClientError

                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException"}},
                    "PutItem",
                )
            stored["ids"] = list(ids)
            return stored["ids"]

        seed = os.path.join(os.path.dirname(__file__), "..", "allowlist.json")
        with patch.dict(os.environ, {"ALLOW_LIST_PATH": seed}), patch(
            "application.task_store.get_allowlist_ids", side_effect=get_ids
        ), patch("application.task_store.put_allowlist_ids", side_effect=put_ids), patch(
            "application.task_store.tasks_table_name", return_value="agentic-work-tasks"
        ):
            self.assertTrue(self.allow_list.is_allowed_user("kyopark2014@gmail.com"))
            self.assertIn("kyopark2014@gmail.com", stored["ids"] or [])

            stored["ids"] = ["only@example.com"]
            self.allow_list.load_allowed_ids.cache_clear()
            self.assertTrue(self.allow_list.is_allowed_user("only@example.com"))
            self.assertFalse(self.allow_list.is_allowed_user("kyopark2014@gmail.com"))

    def test_missing_list_fails_closed(self):
        with patch("application.task_store.get_allowlist_ids", return_value=None), patch.object(
            self.allow_list, "resolve_allowlist_path", return_value=None
        ):
            self.assertFalse(self.allow_list.is_allowed_user("alice@example.com"))
            with self.assertRaises(HTTPException) as raised:
                self.allow_list.require_allowed_user("alice@example.com")
            self.assertEqual(raised.exception.status_code, 403)

    def test_seed_parser_accepts_ids_object(self):
        self.assertEqual(
            self.allow_list._parse_ids(json.loads('{"ids": ["A@Example.com"]}')),
            ["a@example.com"],
        )
