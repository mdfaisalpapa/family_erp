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

	def test_parse_gyftr_multi_voucher_real_template(self):
		from family_erp.tasks.parsers.gyftr import parse_gyftr_email_vouchers

		html = """
		<html><body>
		<p>Dear Customer, Please find your Instant Voucher details below:</p>
		<p>Amazon Fresh E-Gift Card Code ABC123 Value 2000 PIN 6014867391878411 Valid Till 17 Dec 2027 ,
		For Important Instructions Click Here</p>
		<p>Zepto E-Gift Card Code ZEP999 Value 1000 PIN 262754 Valid Till 31 Dec 2027 ,
		For Important Instructions Click Here</p>
		</body></html>
		"""
		vouchers = parse_gyftr_email_vouchers(
			subject="Confidential - Your Gift Voucher details from GyFTR via HDFC Bank SmartBuy",
			body=html,
			tx_date="2026-12-19",
		)
		self.assertEqual(len(vouchers), 2)
		self.assertEqual(vouchers[0]["brand"], "Amazon Fresh E-Gift Card")
		self.assertEqual(vouchers[0]["amount"], 2000.0)
		self.assertTrue(vouchers[0]["reference_no"].startswith("PINSHA:"))
		self.assertNotIn("6014867391878411", vouchers[0]["reference_no"])
		self.assertEqual(vouchers[0]["voucher_ref_id"], vouchers[0]["reference_no"])
		self.assertEqual(vouchers[1]["brand"], "Zepto E-Gift Card")
		self.assertEqual(vouchers[1]["amount"], 1000.0)
		self.assertTrue(vouchers[1]["reference_no"].startswith("PINSHA:"))
		self.assertNotIn("262754", vouchers[1]["reference_no"])

	def test_audit_fixes_regressions(self):
		from types import SimpleNamespace
		from family_erp.tasks import email_statements as es
		from family_erp.tasks.parsers import indian_banks as ib
		from family_erp.tasks.parsers import tx_alerts as ta
		from family_erp.tasks.parsers.gyftr import parse_gyftr_email as parse_gyftr
		from family_erp.api.wealth_alerts import compute_fifo_gains
		from family_erp.utils import rules_engine as re_mod

		# email_statements amount parsing & Kotak vs HDFC detection
		self.assertEqual(es._parse_amount_val("Rs. 1,234.50"), 1234.5)
		self.assertEqual(es._parse_amount_val("1,234.50-"), -1234.5)
		self.assertEqual(es._parse_amount_val("1,234.50 (Withdraw)"), 1234.5)
		self.assertFalse(es._is_kotak_cc_statement(["HDFC Bank Credit Card Statement\nKOTAK GENERAL INSURANCE 5000"]))
		self.assertEqual(es._detect_page_account_suffix("Card xxxx1234"), "1234")

		# tx_alerts regressions
		alert = ta.parse_tx_alert_email(
			subject="Card Spend Alert",
			body="Rs. 500.00 spent at SWIGGY on Dec 25, 2026. Available limit on card XX1234: Rs. 1,00,000.00.",
			received_on="2026-12-25",
		)
		self.assertIsNotNone(alert)
		self.assertEqual(alert["amount"], 500.0)
		self.assertEqual(alert["tx_date"], "2026-12-25")
		self.assertEqual(alert["tx_type"], "Expense")

		# gyftr Order No. and promo discount guard
		g = parse_gyftr(
			subject="GyFTR Order Confirmation",
			body="Order No. 12345678 Denomination: Rs. 1000 Save up to Rs. 5,000",
			tx_date="2026-12-20",
		)
		self.assertIsNotNone(g)
		self.assertEqual(g["order_id"], "12345678")
		self.assertEqual(g["amount_paid"], 1000.0)

		# DBS CC does not treat plain merchant word as ref
		dummy_rule = SimpleNamespace(section_filter="All Rows", target_account="", default_counter_account="")
		dbs_rows = ib._extract_dbs_cc_rows(
			["DOMESTIC TRANSACTIONS\n01-12-2026 Swiggy Instamart Bangalore 250.00 Dr"],
			dummy_rule,
			[],
		)
		self.assertEqual(len(dbs_rows), 1)
		self.assertNotEqual((dbs_rows[0].get("reference_no") or "").lower(), "swiggy")

		# FIFO Buy lot with price=0 uses amount/units
		fifo = compute_fifo_gains([
			{"date": "2025-01-01", "symbol": "TEST", "lot_type": "Buy", "units": 10, "price": 0, "amount": 1000},
			{"date": "2025-06-01", "symbol": "TEST", "lot_type": "Sell", "units": 10, "price": 150, "amount": 1500},
		])
		self.assertAlmostEqual(fifo["stcg"], 500.0, places=2)

		# rules_engine OR-mode rule is NOT disjoint against negated description_contains
		r1 = {"match_all": 0, "triggers": [
			{"trigger_type": "description_contains", "trigger_value": "amazon", "negated": 0},
			{"trigger_type": "amount_is", "trigger_value": "500", "negated": 0},
		]}
		r2 = {"match_all": 1, "triggers": [
			{"trigger_type": "description_contains", "trigger_value": "amazon", "negated": 1},
		]}
		self.assertFalse(re_mod._rules_disjoint(r1, r2))

	def test_parse_gyftr_reference_id_and_gcid_labels(self):
		from family_erp.tasks.parsers.gyftr import parse_gyftr_email_vouchers

		body = (
			"Please find your instant voucher details. "
			"Amazon Gift Card Code XYZ1 Value 2000 Reference ID 6014880782409145 Valid Till 11 Jun 2027 "
			"Amazon E-Gift Card Code XYZ2 Value 250 GCID 6014880782988003 Valid Till 17 Nov 2026"
		)
		vouchers = parse_gyftr_email_vouchers(subject="GyFTR", body=body, tx_date="2026-06-11")
		self.assertEqual(len(vouchers), 2)
		self.assertEqual(vouchers[0]["reference_no"], "6014880782409145")
		self.assertEqual(vouchers[0]["brand"], "Amazon Gift Card")
		self.assertEqual(vouchers[1]["reference_no"], "6014880782988003")
		self.assertEqual(vouchers[1]["brand"], "Amazon E-Gift Card")

	def test_merge_row_note_preserves_sticky_prefixes(self):
		from family_erp.tasks.email_statements import _merge_row_note

		merged = _merge_row_note("Alert: alerts@hdfcbank.net [Ref: 123456]", "Rule: Swiggy")
		self.assertTrue(merged.startswith("Alert: alerts@hdfcbank.net [Ref: 123456]"))
		self.assertIn("Rule: Swiggy", merged)

		merged_cleared = _merge_row_note("Alert: alerts@hdfcbank.net", "")
		self.assertEqual(merged_cleared, "Alert: alerts@hdfcbank.net")

		merged_gyftr = _merge_row_note("GyFTR auto-parsed (Face ₹2000, Disc ₹0)", "Refund for ACC-JV-1 (Ref: 999)")
		self.assertTrue(merged_gyftr.startswith("GyFTR auto-parsed"))
		self.assertIn("Refund for ACC-JV-1", merged_gyftr)

		# Regular rule notes are replaced cleanly
		self.assertEqual(_merge_row_note("Rule: Old Rule", "Rule: New Rule"), "Rule: New Rule")
		self.assertEqual(_merge_row_note("Rule: Old Rule", ""), "")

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

	def test_extract_cc_statement_meta_all_banks(self):
		from family_erp.tasks.parsers.indian_banks import extract_cc_statement_meta

		cases = [
			(
				"HDFC",
				[
					"Infinia Credit Card Statement\n"
					"Statement Date 12 Dec, 2026\n"
					"PREVIOUS STATEMENT DUES FINANCE CHARGES TOTAL AMOUNT DUE\n"
					"RECEIVED (Current Billing Cycle)\n"
					"_ C12,211.00\n"
					"(Including Cash) AVAILABLE CREDIT LIMIT MINIMUM DUE DUE DATE\n"
					"C620.00 01 Jan, 2027\n"
				],
				{"statement_date": "2026-12-12", "due_date": "2027-01-01", "total_amount_due": 12211.0},
			),
			(
				"SBI",
				[
					"*Total Amount Due ( ` )\n"
					"38,000.00\n"
					"Credit Limit( ` ) (including cash) Cash Limit ( ` )(as part of credit limit) Statement Date\n"
					"4,01,000.00 1,20,300.00 07 Dec 2026\n"
					"Available Credit Limit ( ` ) Available Cash Limit ( ` ) Payment Due Date\n"
					"3,64,569.66 1,20,300.00 27 Dec 2026\n"
				],
				{"statement_date": "2026-12-07", "due_date": "2026-12-27", "total_amount_due": 38000.0},
			),
			(
				"Axis",
				[
					"Total Payment Due Minimum Payment Due Statement Period Payment Due Date Statement Generation Date\n"
					"393.00 Dr 100.00 Dr 14/10/2026 - 12/11/2026 02/12/2026 12/11/2026\n"
				],
				{"statement_date": "2026-11-12", "due_date": "2026-12-02", "total_amount_due": 393.0},
			),
			(
				"Kotak",
				["Billing Date 15-Nov-2026\nDue Date 03-Dec-2026\nTotal Amount Due (TAD) ₹ 13,618.44\n"],
				{"statement_date": "2026-11-15", "due_date": "2026-12-03", "total_amount_due": 13618.44},
			),
			(
				"AU",
				[
					"Statement for your credit card ending with 9198 (16 Oct - 15 Nov 2026)\n"
					"Payment due date 05 Dec 2026 Pay Now EMIs ₹0.00\n"
					"Total amount due ₹11,556.33\n"
				],
				{"statement_date": "2026-11-15", "due_date": "2026-12-05", "total_amount_due": 11556.33},
			),
			(
				"SC",
				["Statement Date : 13 Jan 2026\nPayment Due Date : 04 Feb 2026\nTotal Payment Due (INR) : 1,009.80\n"],
				{"statement_date": "2026-01-13", "due_date": "2026-02-04", "total_amount_due": 1009.8},
			),
			(
				"DBS",
				["Statement Cycle: 18 April 2026\nTotal Amount Due: `0.00\nPayment Due Date:08 May 2026\n"],
				{"statement_date": "2026-04-18", "due_date": "2026-05-08", "total_amount_due": 0.0},
			),
		]
		for label, pages, expected in cases:
			with self.subTest(bank=label):
				self.assertEqual(extract_cc_statement_meta(pages), expected)
		self.assertIsNone(extract_cc_statement_meta([]))

	def test_csv_response_helper(self):
		from types import SimpleNamespace
		import frappe
		from family_erp.api.tools import _csv_response

		orig_resp = getattr(frappe.local, "response", None)
		frappe.local.response = SimpleNamespace()
		try:
			_csv_response("test.csv", ["Date", "Amount", "Note"], [["2026-12-20", 123.45, "=cmd|'/C calc'!A0"]])
			self.assertEqual(frappe.local.response.filename, "test.csv")
			self.assertEqual(frappe.local.response.type, "download")
			content = frappe.local.response.filecontent.decode("utf-8-sig")
			self.assertIn("Date,Amount,Note", content)
			self.assertIn("2026-12-20,123.45,'=cmd|", content)
		finally:
			if orig_resp is not None:
				frappe.local.response = orig_resp
