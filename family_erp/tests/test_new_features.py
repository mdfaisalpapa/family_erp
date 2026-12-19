# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import unittest

from family_erp.tasks.parsers.gyftr import parse_gyftr_email


class TestNewFeatures(unittest.TestCase):
	def test_parse_gyftr_email_with_discount(self):
		res = parse_gyftr_email(
			subject="Your Amazon Pay Gift Card Voucher Order",
			body="Order ID: GYF123456789 Denomination: Rs. 5000 Discount: Rs. 250 Amount Paid: Rs. 4750",
			tx_date="2026-12-20",
		)
		self.assertIsNotNone(res)
		self.assertEqual(res["order_id"], "GYF123456789")
		self.assertEqual(res["face_value"], 5000.0)
		self.assertEqual(res["discount"], 250.0)
		self.assertEqual(res["amount_paid"], 4750.0)
		self.assertEqual(res["tx_type"], "Expense")
		self.assertIn("Disc ₹250", res["narration"])

	def test_parse_gyftr_email_fallback_amounts(self):
		res = parse_gyftr_email(
			subject="GyFTR Order Confirmation",
			body="Voucher delivered for ₹2,000.00. You paid ₹1,920.00.",
			tx_date="2026-12-19",
		)
		self.assertIsNotNone(res)
		self.assertEqual(res["face_value"], 2000.0)
		self.assertEqual(res["amount_paid"], 1920.0)
		self.assertEqual(res["discount"], 80.0)

	def test_parse_gyftr_email_empty(self):
		self.assertIsNone(parse_gyftr_email(subject="Hello", body="No prices here"))

	def test_modules_importable(self):
		import importlib

		for mod in (
			"family_erp.api.tools",
			"family_erp.api.leases",
			"family_erp.api.pending_inbox",
			"family_erp.api.savings",
			"family_erp.api.insights",
			"family_erp.api.amazon",
			"family_erp.api.tneb",
			"family_erp.tasks.digest",
			"family_erp.tasks.parsers.indian_banks",
		):
			self.assertIsNotNone(importlib.import_module(mod))

	def test_indian_bank_parsers_empty_input(self):
		from types import SimpleNamespace
		from family_erp.tasks.parsers import indian_banks as ib

		dummy_rule = SimpleNamespace(section_filter="All Rows", target_account="", default_counter_account="")
		for fn_name in (
			"_extract_hdfc_cc_rows",
			"_extract_sbi_cc_rows",
			"_extract_au_cc_rows",
			"_extract_kotak_cc_rows",
			"_extract_hdfc_bank_rows",
			"_extract_canara_bank_rows",
		):
			fn = getattr(ib, fn_name)
			self.assertEqual(fn([], dummy_rule, []), [])

	def test_csv_response_helper(self):
		from types import SimpleNamespace
		import frappe
		from family_erp.api.tools import _csv_response

		orig_resp = getattr(frappe.local, "response", None)
		frappe.local.response = SimpleNamespace()
		try:
			_csv_response("test.csv", ["Date", "Amount"], [["2026-12-20", 123.45]])
			self.assertEqual(frappe.local.response.filename, "test.csv")
			self.assertEqual(frappe.local.response.type, "download")
			content = frappe.local.response.filecontent.decode("utf-8-sig")
			self.assertIn("Date,Amount", content)
			self.assertIn("2026-12-20,123.45", content)
		finally:
			if orig_resp is not None:
				frappe.local.response = orig_resp
