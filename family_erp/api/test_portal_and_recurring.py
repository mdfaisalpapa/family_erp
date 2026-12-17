import datetime
import types
import unittest
from unittest.mock import MagicMock, patch

import frappe
from family_erp.api.portal_common import (
	classify_account_group,
	normalize_tx_type,
	resolve_portal_company,
)
from family_erp.recurring import _should_deactivate, advance_run_date


class TestPortalCommon(unittest.TestCase):
	def test_normalize_tx_type(self):
		self.assertEqual(normalize_tx_type("Withdrawal"), "Expense")
		self.assertEqual(normalize_tx_type("Deposit"), "Income")
		self.assertEqual(normalize_tx_type("Transfer"), "Transfer")

	def test_classify_account_group(self):
		self.assertEqual(classify_account_group({"account_type": "Bank"}), "Bank")
		self.assertEqual(classify_account_group({"account_name": "HDFC Credit Card"}), "Credit Card")
		self.assertEqual(classify_account_group({"account_name": "Due from Spouse"}), "Family Clearing")
		self.assertEqual(classify_account_group({"root_type": "Expense"}), "Expense")

	def test_resolve_portal_company_rejects_guest(self):
		def fake_throw(msg, exc=Exception, **kwargs):
			raise exc(msg)

		with (
			patch.object(frappe, "session", types.SimpleNamespace(user="Guest")),
			patch("family_erp.api.portal_common._", side_effect=lambda s: s),
			patch.object(frappe, "throw", side_effect=fake_throw),
		):
			with self.assertRaises(frappe.PermissionError):
				resolve_portal_company()

	def test_resolve_portal_company_locks_user_permission(self):
		mock_db = types.SimpleNamespace(exists=MagicMock(return_value=True))
		with (
			patch.object(frappe, "session", types.SimpleNamespace(user="family@example.com")),
			patch.object(frappe, "get_roles", return_value=["Family Portal User"]),
			patch.object(frappe, "get_all", return_value=["Faisal Household"]),
			patch.object(frappe, "db", mock_db),
		):
			company, can_write = resolve_portal_company()
			self.assertEqual(company, "Faisal Household")
			self.assertTrue(can_write)

	def test_resolve_portal_company_readonly_without_portal_role(self):
		mock_db = types.SimpleNamespace(exists=MagicMock(return_value=True))
		with (
			patch.object(frappe, "session", types.SimpleNamespace(user="viewer@example.com")),
			patch.object(frappe, "get_roles", return_value=["Family Viewer"]),
			patch.object(frappe, "get_all", return_value=["Faisal Household"]),
			patch.object(frappe, "db", mock_db),
		):
			company, can_write = resolve_portal_company()
			self.assertEqual(company, "Faisal Household")
			self.assertFalse(can_write)


class TestRecurring(unittest.TestCase):
	def test_advance_run_date_monthly_clamps_day(self):
		# Jan 31 + 1 month -> Feb 28 (non-leap year 2026)
		nxt = advance_run_date(datetime.date(2026, 1, 31), "Monthly", interval=1, day_of_month=31)
		self.assertEqual(nxt, datetime.date(2026, 2, 28))

	def test_advance_run_date_weekly(self):
		nxt = advance_run_date(datetime.date(2026, 12, 1), "Weekly", interval=2)
		self.assertEqual(nxt, datetime.date(2026, 12, 15))

	def test_should_deactivate(self):
		rule_end = types.SimpleNamespace(end_date="2026-12-10", max_occurrences=0, repetitions_done=1)
		self.assertTrue(_should_deactivate(rule_end, "2026-12-11"))
		self.assertFalse(_should_deactivate(rule_end, "2026-12-10"))

		rule_max = types.SimpleNamespace(end_date=None, max_occurrences=3, repetitions_done=3)
		self.assertTrue(_should_deactivate(rule_max, "2026-12-20"))
