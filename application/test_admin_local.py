"""Local auth bypass treats every logged-in user as admin."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException


class AdminLocalBypassTests(unittest.TestCase):
    def test_local_bypass_grants_admin_to_any_user(self):
        from application.api import routes_admin as admin

        request = MagicMock()
        with patch.object(admin, "local_auth_bypass_enabled", return_value=True):
            self.assertTrue(admin.is_admin_request(request, "ksdyb"))
            with patch.object(admin, "require_user_id", return_value="ksdyb"):
                self.assertEqual(admin.require_admin(request), "ksdyb")

    def test_without_bypass_non_admin_is_forbidden(self):
        from application.api import routes_admin as admin

        request = MagicMock()
        with patch.object(admin, "local_auth_bypass_enabled", return_value=False), patch.object(
            admin, "is_admin_user", return_value=False
        ), patch.object(admin, "require_user_id", return_value="ksdyb"):
            self.assertFalse(admin.is_admin_request(request, "ksdyb"))
            with self.assertRaises(HTTPException) as raised:
                admin.require_admin(request)
            self.assertEqual(raised.exception.status_code, 403)

    def test_without_bypass_configured_admin_is_allowed(self):
        from application.api import routes_admin as admin

        request = MagicMock()
        with patch.object(admin, "local_auth_bypass_enabled", return_value=False), patch.object(
            admin, "is_admin_user", return_value=True
        ), patch.object(admin, "require_user_id", return_value="kyopark2014@gmail.com"):
            self.assertTrue(admin.is_admin_request(request, "kyopark2014@gmail.com"))
            self.assertEqual(admin.require_admin(request), "kyopark2014@gmail.com")
