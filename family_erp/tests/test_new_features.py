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
