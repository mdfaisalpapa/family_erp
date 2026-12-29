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
		<p>Amazon Fresh E-Gift Card Code ABC123 Value 2000 PIN 6014000000000001 Valid Till 17 Dec 2027 ,
		For Important Instructions Click Here</p>
		<p>Zepto E-Gift Card Code ZEP999 Value 1000 PIN 100001 Valid Till 31 Dec 2027 ,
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
		self.assertNotIn("6014000000000001", vouchers[0]["reference_no"])
		self.assertEqual(vouchers[0]["voucher_ref_id"], vouchers[0]["reference_no"])
		self.assertEqual(vouchers[1]["brand"], "Zepto E-Gift Card")
		self.assertEqual(vouchers[1]["amount"], 1000.0)
		self.assertTrue(vouchers[1]["reference_no"].startswith("PINSHA:"))
		self.assertNotIn("100001", vouchers[1]["reference_no"])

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
			"Amazon Gift Card Code XYZ1 Value 2000 Reference ID 6014000000000002 Valid Till 11 Jun 2027 "
			"Amazon E-Gift Card Code XYZ2 Value 250 GCID 6014000000000003 Valid Till 17 Nov 2026"
		)
		vouchers = parse_gyftr_email_vouchers(subject="GyFTR", body=body, tx_date="2026-06-11")
		self.assertEqual(len(vouchers), 2)
		self.assertEqual(vouchers[0]["reference_no"], "6014000000000002")
		self.assertEqual(vouchers[0]["brand"], "Amazon Gift Card")
		self.assertEqual(vouchers[1]["reference_no"], "6014000000000003")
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

	def test_toggle_account_archive_guards(self):
		from types import SimpleNamespace
		from unittest.mock import MagicMock, patch
		from family_erp.api import portal

		acc_leaf = SimpleNamespace(name="Bank - Old - FH", account_name="Bank - Old", root_type="Asset", is_group=0)
		fake_doc = MagicMock()
		fake_doc.name = acc_leaf.name
		fake_doc.account_name = acc_leaf.account_name
		fake_doc.root_type = acc_leaf.root_type
		fake_doc.is_group = 0
		fake_doc.disabled = 0

		mock_frappe = MagicMock()
		mock_frappe.flags = SimpleNamespace(ignore_permissions=False)
		mock_frappe.session = SimpleNamespace(user="test@example.com")
		mock_frappe.get_doc.return_value = fake_doc
		mock_frappe.throw.side_effect = lambda msg, *a, **kw: (_ for _ in ()).throw(ValueError(msg))

		with (
			patch.object(portal, "frappe", mock_frappe),
			patch.object(portal, "_", side_effect=lambda s: s),
			patch.object(portal, "flt", side_effect=lambda v, p=None: round(float(v or 0), p) if p is not None else float(v or 0)),
			patch.object(portal, "_resolve_portal_company", return_value=("Faisal Household", True)),
			patch.object(portal, "_validate_account_belongs_to", return_value=acc_leaf),
			patch.object(portal, "_get_user_preferences", return_value={"pinned_accounts": [acc_leaf.name]}),
			patch.object(portal, "save_preferences") as mock_save_prefs,
		):
			# Non-zero balance must block archiving
			mock_frappe.db.sql.return_value = [(250.0,)]
			with self.assertRaises(ValueError):
				portal.toggle_account_archive(acc_leaf.name, archive=1)
			fake_doc.save.assert_not_called()

			# Zero balance archives & unpins
			mock_frappe.db.sql.return_value = [(0.0,)]
			res = portal.toggle_account_archive(acc_leaf.name, archive=1)
			self.assertTrue(res["ok"])
			self.assertTrue(res["is_archived"])
			self.assertEqual(fake_doc.disabled, 1)
			fake_doc.save.assert_called_once()
			mock_save_prefs.assert_called_once_with(pinned_accounts=[])

			# Unarchive re-enables
			res2 = portal.toggle_account_archive(acc_leaf.name, archive=0)
			self.assertTrue(res2["ok"])
			self.assertFalse(res2["is_archived"])
			self.assertEqual(fake_doc.disabled, 0)

	def test_sbi_unipay_parser_and_mapping(self):
		from family_erp.tasks.parsers.sbi_unipay import (
			match_unipay_from_account,
			match_unipay_to_account,
			parse_sbi_unipay_email,
		)

		ok = parse_sbi_unipay_email(
			subject="SBI Unipay - Bill Payment Success notification",
			body=(
				"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
				"Your bill payment transaction through SBI Unipay has been successfully processed. "
				"Biller Name: HDFC Credit Card Transaction Amount : 943.00 "
				"Transaction Date : 21-12-2026 06:41:25 AM "
				"Transaction reference No.: SB000000000000000001 "
				"For any queries please write to us at support.unipay@sbi.co.in."
			),
			to_address="parent@example.com",
		)
		self.assertEqual(ok["status"], "Success")
		self.assertEqual(ok["tx_date"], "2026-12-21")
		self.assertEqual(ok["amount"], 943.0)
		self.assertEqual(ok["biller_name"], "HDFC Credit Card")
		self.assertEqual(ok["reference_no"], "SB000000000000000001")

		fail = parse_sbi_unipay_email(
			subject="SBI Unipay - Bill Payment Failure Notification",
			body=(
				"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
				"Your transaction of Rs. 50000 for HDFC Credit Card under reference no. SB000000000000000002 is Failed."
			),
			received_on="2026-12-01",
		)
		self.assertEqual(fail["status"], "Failed")
		self.assertEqual(fail["reference_no"], "SB000000000000000002")

		banks = ["Bank - SBI Faisal - FH", "Bank - SBI Saba - FH", "Bank - SBI Ibbu - FH"]
		sample_map = {
			"spouse@example.com": "Bank - SBI Saba",
			"member@example.com": "Bank - SBI Ibbu",
			"faisal": "Bank - SBI Faisal",
		}
		self.assertEqual(match_unipay_from_account(banks, recipient_email="spouse@example.com", custom_map=sample_map), "Bank - SBI Saba - FH")
		self.assertEqual(match_unipay_from_account(banks, recipient_email="member@example.com", custom_map=sample_map), "Bank - SBI Ibbu - FH")
		self.assertEqual(match_unipay_from_account(banks, outer_subject="SBI Faisal UNIPAY Bulk Transactions", custom_map=sample_map), "Bank - SBI Faisal - FH")

		cards = [
			{"account": "Credit Card - Hdfc Infinia - FH", "account_name": "Credit Card - Hdfc Infinia", "statement_amount_due": 12211.0, "statement_due_remaining": 12211.0},
			{"account": "Credit Card - HDFC TATA Neu - FH", "account_name": "Credit Card - HDFC TATA Neu", "statement_amount_due": 943.0, "statement_due_remaining": 943.0},
			{"account": "Credit Card - SBI CB - FH", "account_name": "Credit Card - SBI CB", "statement_amount_due": 38000.0, "statement_due_remaining": 38000.0},
			{"account": "Credit Card - SBI Simply Click - FH", "account_name": "Credit Card - SBI Simply Click", "statement_amount_due": 0.0, "statement_due_remaining": 0.0},
			{"account": "Credit Card - AU Bank - FH", "account_name": "Credit Card - AU Bank", "statement_amount_due": 10013.0, "statement_due_remaining": 10013.0},
		]
		self.assertEqual(match_unipay_to_account("HDFC Credit Card", 943.0, cards)[0], "Credit Card - HDFC TATA Neu - FH")
		self.assertEqual(match_unipay_to_account("HDFC Credit Card", 10000.0, cards)[0], "Credit Card - Hdfc Infinia - FH")
		self.assertEqual(match_unipay_to_account("HDFC Credit Card", 500.0, cards)[0], "")
		self.assertEqual(match_unipay_to_account("SBI Card", 36000.0, cards)[0], "Credit Card - SBI CB - FH")
		self.assertEqual(match_unipay_to_account("AU Bank Credit Card", 10556.33, cards)[0], "Credit Card - AU Bank - FH")

		from family_erp.tasks.parsers.sbi_unipay import parse_sbi_unipay_attachments
		inline_bulk = (
			"From: donotreply.bbps@alerts.sbi.bank.in To: spouse@example.com "
			"Subject: SBI Unipay - Bill Payment Success notification Date: Wed, 02 Dec 2026 06:46:00 +0530 "
			"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
			"Biller Name: Kotak Mahindra Bank Credit Card Transaction Amount : 13618.44 "
			"Transaction Date : 02-12-2026 06:46:00 AM Transaction reference No.: SB000000000000000003 "
			"Best Regards, SBI Unipay "
			"From: donotreply.bbps@alerts.sbi.bank.in To: spouse@example.com "
			"Subject: SBI Unipay - Bill Payment Failure Notification Date: Wed, 02 Dec 2026 06:22:10 +0530 "
			"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
			"Your transaction of Rs. 13618.44 for Kotak Mahindra Bank Credit Card under reference no. SB000000000000000004 is Failed."
		)
		s_items, f_items = parse_sbi_unipay_attachments([], outer_subject="Bulk", body=inline_bulk)
		self.assertEqual(len(s_items), 1)
		self.assertEqual(s_items[0]["reference_no"], "SB000000000000000003")
		self.assertEqual(s_items[0]["recipient_email"], "spouse@example.com")
		self.assertEqual(len(f_items), 1)
		self.assertEqual(f_items[0]["reference_no"], "SB000000000000000004")

	def test_ledger_events_hooks(self):
		from types import SimpleNamespace
		from unittest.mock import MagicMock, patch
		from family_erp.utils import ledger_events

		mock_frappe = MagicMock()
		mock_frappe.get_all.return_value = ["user@example.com"]
		with patch.object(ledger_events, "frappe", mock_frappe):
			ft = SimpleNamespace(
				doctype="Family Transaction",
				name="FT-2026-99999",
				company="",
				primary_company="Faisal Household",
				family_company="Farida Begum",
			)
			ledger_events.on_ledger_doc_change(ft, "on_submit")
			self.assertEqual(mock_frappe.cache.set_value.call_count, 2)
			self.assertEqual(mock_frappe.publish_realtime.call_count, 2)
			for c in mock_frappe.publish_realtime.call_args_list:
				self.assertEqual(c.kwargs.get("user"), "user@example.com")
			keys = {c.args[0] for c in mock_frappe.cache.set_value.call_args_list}
			self.assertEqual(keys, {"family_ledger_version::Faisal Household", "family_ledger_version::Farida Begum"})
			mock_frappe.cache.get_value.return_value = "123456789"
			self.assertEqual(ledger_events.get_ledger_version_token("Faisal Household"), "123456789")

	def test_hooks_doc_events_merged(self):
		from family_erp import hooks

		je_submit = hooks.doc_events["Journal Entry"]["on_submit"]
		if isinstance(je_submit, str):
			je_submit = [je_submit]
		self.assertIn("family_erp.api.automation_rules.apply_automation_rules_to_je", je_submit)
		self.assertIn("family_erp.utils.ledger_events.on_ledger_doc_change", je_submit)
		self.assertEqual(
			hooks.doc_events["Journal Entry"]["on_cancel"],
			"family_erp.utils.ledger_events.on_ledger_doc_change",
		)
		self.assertIn("Family Transaction", hooks.doc_events)
		self.assertIn("Quick Expense", hooks.doc_events)
		self.assertIn("Company", hooks.doc_events)

	def test_email_statement_log_allows_ignored_and_table_parser_signs(self):
		import json
		from pathlib import Path
		from types import SimpleNamespace
		from family_erp.tasks.email_statements import _normalize_table_rows

		meta_path = (
			Path(__file__).resolve().parent.parent
			/ "family_erp"
			/ "doctype"
			/ "email_statement_log"
			/ "email_statement_log.json"
		)
		meta = json.loads(meta_path.read_text())
		status_field = next(f for f in meta["fields"] if f["fieldname"] == "status")
		self.assertIn("Ignored", status_field["options"].splitlines())

		rule = SimpleNamespace(date_format="auto", debit_tx_type="Expense", credit_tx_type="Income")
		rows = _normalize_table_rows(
			[
				["Date", "Narration", "Debit", "Credit"],
				["2026-12-10", "Swiggy", "500.00 Dr", ""],
				["2026-12-11", "Refund", "", "200.00 Cr"],
			],
			rule,
		)
		self.assertEqual(len(rows), 2)
		self.assertEqual(rows[0]["tx_type"], "Expense")
		self.assertEqual(rows[0]["amount"], 500.0)
		self.assertEqual(rows[1]["tx_type"], "Income")
		self.assertEqual(rows[1]["amount"], 200.0)

		drcr_rows = _normalize_table_rows(
			[
				["Date", "Particulars", "Amount (Dr/Cr)"],
				["2026-12-12", "Fuel", "1,250.00 Dr"],
				["2026-12-13", "Interest", "120.00 Cr"],
			],
			rule,
		)
		self.assertEqual(len(drcr_rows), 2)
		self.assertEqual(drcr_rows[0]["tx_type"], "Expense")
		self.assertEqual(drcr_rows[0]["amount"], 1250.0)
		self.assertEqual(drcr_rows[1]["tx_type"], "Income")
		self.assertEqual(drcr_rows[1]["amount"], 120.0)

	def test_batch_parser_and_meta_regressions(self):
		from family_erp.tasks.parsers.gyftr import parse_gyftr_email
		from family_erp.tasks.parsers.indian_banks import extract_cc_statement_meta
		from family_erp.tasks.parsers.sbi_unipay import _safe_decode, match_unipay_to_account

		# GyFTR promo discount > face value cleared even when paid_m matched; no scientific notation
		g = parse_gyftr_email(
			subject="GyFTR Order Confirmation",
			body="Order ID: GYF999 Denomination: Rs. 1,000,000 Discount: Rs. 5,000,000 Amount Paid: Rs. 1,000,000",
			tx_date="2026-12-20",
		)
		self.assertEqual(g["discount"], 0.0)
		self.assertEqual(g["amount_paid"], 1000000.0)
		self.assertNotIn("e+", g["narration"].lower())

		# SBI UniPay unknown charset does not raise LookupError
		self.assertEqual(_safe_decode(b"hello", "unknown-8bit"), "hello")

		# SBI UniPay custom_biller_map >1 card falls through to statement due matching
		cards = [
			{"account": "Card A - FH", "account_name": "Card A", "statement_amount_due": 5000.0, "statement_due_remaining": 5000.0},
			{"account": "Card B - FH", "account_name": "Card B", "statement_amount_due": 1200.0, "statement_due_remaining": 1200.0},
		]
		picked, _ = match_unipay_to_account(
			"MyCustomBiller",
			1200.0,
			cards,
			custom_biller_map={"mycustombiller": ["Card A - FH", "Card B - FH"]},
		)
		self.assertEqual(picked, "Card B - FH")

		# Axis CC meta parser must not capture a year token like 2026 as total_amount_due
		meta = extract_cc_statement_meta([
			"Total Payment Due Minimum Payment Due Statement Period Payment Due Date Statement Generation Date\n"
			"14/10/2026 - 12/11/2026 02/12/2026 12/11/2026\n"
		])
		self.assertIsNotNone(meta)
		self.assertNotEqual(meta.get("total_amount_due"), 2026.0)

	def test_groww_parser_and_linked_holdings_no_double_count(self):
		import io
		from types import SimpleNamespace
		import openpyxl
		from unittest.mock import MagicMock, patch
		from family_erp.tasks.parsers.groww import (
			is_groww_statement_message,
			parse_groww_capital_gains_xlsx,
			parse_groww_tchs_pdf,
		)
		from family_erp.api import strategic

		# Wrapped 12-char ISIN across lines (observed in MF statement)
		fake_page = MagicMock()
		fake_page.extract_text.return_value = (
			"BO ID: 1200000000000001\nPAN number: ABCDE1234F\n"
			"HOLDINGS BALANCE\nAs on 31-10-2026\n"
			"INF179K01YM HDFC SDF D-GROW 8468.61 8468.61 0.00 0.00 0.00 0.00 0.00 0.00 35.28 298772.60\n"
			"7\n298772.60\nTotal\n"
		)
		fake_pdf = MagicMock()
		fake_pdf.__enter__.return_value = SimpleNamespace(pages=[fake_page])
		with patch("pdfplumber.open", return_value=fake_pdf):
			tchs = parse_groww_tchs_pdf(b"%PDF-mock")
		self.assertEqual(len(tchs["holdings"]), 1)
		self.assertEqual(tchs["holdings"][0]["isin"], "INF179K01YM7")
		self.assertEqual(tchs["holdings"][0]["asset_class"], "Mutual Fund")
		self.assertEqual(tchs["holdings"][0]["current_value"], 298772.6)

		self.assertTrue(is_groww_statement_message(subject="Groww Bulk Statements"))
		self.assertTrue(is_groww_statement_message(attachments=[{"filename": "tchs_1200000000000002_NOVEMBER.pdf"}]))
		self.assertFalse(is_groww_statement_message(subject="Swiggy Order", from_address="noreply@swiggy.in"))

		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = "Capital gains"
		ws.append([None, None, "Name", "Test User"])
		ws.append([None, None, "Debt (Specified - Other than Equity)", 308.33, 0.0])
		ws.append(["CAPITAL GAINS STATEMENT FOR FY 2025-26"])
		ws.append(["Scheme Name", "Scheme Code", "Category", "Folio Number", "Purchase Transaction Id", "Purchase Date", "Matched Quantity", "Purchase Price", "Redeem Transaction Id", "Redeem Date", "Grandfathered Nav", "Redeem Price", "Short Term-Capital Gain", "Long Term-Capital Gain"])
		ws.append(["Quant Overnight Fund Direct Growth", "151190", "Debt (Specified - Other than Equity)", "51066", "1001", "2024-04-21", 100.0, 10.0, "2001", "2025-04-11", 0.0, 11.0, 100.0, 0.0])
		buf = io.BytesIO()
		wb.save(buf)
		parsed = parse_groww_capital_gains_xlsx(buf.getvalue())
		self.assertEqual(parsed["fy_label"], "FY 2025-26")
		self.assertEqual(len(parsed["realized_rows"]), 1)
		self.assertEqual(parsed["realized_rows"][0]["stcg"], 100.0)

		from types import SimpleNamespace
		mock_frappe = MagicMock()
		mock_frappe.db.sql.return_value = [SimpleNamespace(root_type="Asset", net=100000.0)]
		with (
			patch.object(strategic, "frappe", mock_frappe),
			patch.object(strategic, "_resolve_portal_company", return_value=("Faisal Household", True)),
			patch.object(
				strategic,
				"_read_holdings",
				return_value=[
					{"name": "Linked Stock", "asset_class": "Stocks", "current_value": 50000.0, "cost_basis": 0.0, "linked_account": "Investment - Faisal Groww - FH"},
					{"name": "External Gold", "asset_class": "Gold", "current_value": 20000.0, "cost_basis": 15000.0},
				],
			),
		):
			mh = strategic.get_manual_holdings()
			self.assertEqual(mh["total_value"], 70000.0)
			self.assertEqual(mh["linked_value"], 50000.0)
			self.assertEqual(mh["unlinked_value"], 20000.0)
			self.assertEqual(mh["combined_net_worth"], 120000.0)

	def test_advisory_tax_regime_comparison(self):
		from family_erp.api.advisory import _compute_regime_advice, _tax_new_regime, _tax_old_regime

		# Under 12L taxable in New Regime -> zero tax via Sec 87A rebate
		self.assertEqual(_tax_new_regime(1200000), 0.0)
		# Above 12L marginal relief kicks in
		self.assertAlmostEqual(_tax_new_regime(1210000), 10400.0, places=2)
		# Old Regime <= 5L -> zero tax via 87A rebate
		self.assertEqual(_tax_old_regime(500000), 0.0)

		rec_new = _compute_regime_advice({"total_income": 1200000, "total_deductions_eligible": 150000})
		self.assertEqual(rec_new["recommended"], "New")
		self.assertEqual(rec_new["tax_new"], 0.0)
		self.assertGreater(rec_new["tax_old"], 0.0)

		rec_old = _compute_regime_advice({"total_income": 2500000, "total_deductions_eligible": 900000})
		self.assertEqual(rec_old["recommended"], "Old")

	def test_family_group_helpers(self):
		from types import SimpleNamespace
		from unittest.mock import patch
		from family_erp.utils import family_group as fg_mod

		fake_fg = SimpleNamespace(
			name="Faisal Household",
			primary_company="Faisal Household",
			head_user="head@example.com",
			is_active=1,
			company_mappings=[
				SimpleNamespace(family_company="Member A"),
				SimpleNamespace(family_company="Member B"),
			],
			members=[
				SimpleNamespace(user="head@example.com", company="Faisal Household", role="Head", status="Active", can_head_manage=1),
				SimpleNamespace(user="a@example.com", company="Member A", role="Member Editor", status="Active", can_head_manage=1),
				SimpleNamespace(user="b@example.com", company="Member B", role="Member Editor", status="Active", can_head_manage=0),
			],
		)
		self.assertTrue(fg_mod.is_group_head("head@example.com", fake_fg))
		self.assertFalse(fg_mod.is_group_head("a@example.com", fake_fg))
		self.assertEqual(fg_mod.get_group_companies(fake_fg), ["Faisal Household", "Member A", "Member B"])
		with (
			patch.object(fg_mod, "_group_doctype_ready", return_value=True),
			patch.object(fg_mod, "get_family_groups_for_user", return_value=["Faisal Household"]),
			patch.object(fg_mod, "frappe") as mock_frappe,
		):
			mock_frappe.get_doc.return_value = fake_fg
			# Member B revoked can_head_manage consent, so Head cannot manage Member B
			self.assertEqual(fg_mod.get_head_manageable_companies("head@example.com"), ["Faisal Household", "Member A"])

		# Phase 2 helpers: group settings resolution & multi-group primary companies
		fake_fg_2 = SimpleNamespace(
			name="Other Household",
			primary_company="Other Household",
			is_active=1,
			statement_email_account="Statement Inbox - Other Household",
			statement_forwarders=[],
		)
		fake_fg.statement_email_account = "Statement Inbox - Faisal Household"
		fake_fg.statement_forwarders = [
			SimpleNamespace(company="Faisal Household", email="Fwd@Example.com"),
			SimpleNamespace(company="Member A", email="other@example.com"),
		]
		with (
			patch.object(fg_mod, "get_family_group_for_company", side_effect=lambda c: fake_fg if c == "Member A" else None),
			patch.object(fg_mod, "frappe") as mock_frappe,
		):
			mock_frappe.get_single.return_value = SimpleNamespace(primary_company="Legacy Primary")
			self.assertIs(fg_mod.get_group_settings_for_company("Member A"), fake_fg)
			self.assertEqual(fg_mod.get_group_settings_for_company("Unmapped").primary_company, "Legacy Primary")

		with patch.object(fg_mod, "get_all_active_family_groups", return_value=[fake_fg, fake_fg_2]):
			self.assertEqual(
				fg_mod.get_all_group_primary_companies(),
				["Faisal Household", "Other Household"],
			)

		from family_erp.tasks import email_statements as es_mod

		with patch.object(es_mod, "get_group_settings_for_company", return_value=fake_fg):
			self.assertEqual(es_mod._get_company_forwarders("Faisal Household"), ["fwd@example.com"])

	def test_cams_cas_parser_wrapped_isins_and_modes(self):
		from family_erp.tasks.parsers.cams import parse_cams_cas_text

		pages = [
			"Consolidated Account Statement\n"
			"01-Apr-2025 To 31-Mar-2026\n"
			"Folio No: 1000000001 PAN: ABCDE1234F KYC: OK\n"
			"B02GZ-Aditya Birla Sun Life ELSS Tax Saver Fund - Direct Plan (Non-Demat) - ISIN: INF209K01UN8(Advisor: Registrar : CAMS\n"
			"Closing Unit Balance: 1,398.414 NAV on 31-Mar-2026: INR 60.97 Total Cost Value: 44,500.00 Market Value on 31-Mar-2026: INR 85,261.30\n"
			"Folio No: 10000002 / 01 PAN: ABCDE1234F KYC: OK\n"
			"HSTOGT-HDFC Short Term Fund - Direct Plan - Growth (Non-Demat) - ISIN: INF179K01 Registrar : CAMS\n"
			"YM7(Advisor: INZ000208032)\n"
			"Closing Unit Balance: 6,071.472 NAV on 31-Mar-2026: INR 34.3596 Total Cost Value: 200,000.00 Market Value on 31-Mar-2026: INR 208,613.35\n",
			"Folio No: 10000003 / 02 PAN: ABCDE1234F PAN: OK\n"
			"P8009-ICICI Prudential Short Term Fund - Direct Plan (Demat) - ISIN: INF109K013N Registrar : CAMS\n"
			"3(Advisor: INZ000208032)\n"
			"Closing Unit Balance: 1,488.776 NAV on 31-Mar-2026: INR 68.4524 Total Cost Value: 100,000.00 Market Value on 31-Mar-2026: INR 101,910.29\n"
			"Folio No: 10000000004 / 0 PAN: ABCDE1234F KYC: OK\n"
			"166OFDGG-quant Mid Cap Fund - Direct Plan (Non Demat) - ISIN: INF966L01887(Advisor: INZ000208032) Registrar :\n"
			"KFINTECH\n"
			"Closing Unit Balance: 206.948 NAV on 31-Mar-2026: INR 212.3571 Total Cost Value: 50,000.00 Market Value on 31-Mar-2026: INR 43,946.88\n",
		]
		res = parse_cams_cas_text(pages)
		self.assertEqual(res["period_from"], "2025-04-01")
		self.assertEqual(res["period_to"], "2026-03-31")
		self.assertEqual(len(res["schemes"]), 4)
		by_isin = {s["isin"]: s for s in res["schemes"]}
		self.assertEqual(set(by_isin.keys()), {"INF209K01UN8", "INF179K01YM7", "INF109K013N3", "INF966L01887"})
		self.assertEqual(by_isin["INF209K01UN8"]["advisor"], "")
		self.assertEqual(by_isin["INF209K01UN8"]["mode"], "Non-Demat")
		self.assertEqual(by_isin["INF179K01YM7"]["registrar"], "CAMS")
		self.assertEqual(by_isin["INF109K013N3"]["mode"], "Demat")
		self.assertEqual(by_isin["INF966L01887"]["registrar"], "KFINTECH")
		self.assertEqual(by_isin["INF966L01887"]["cost_basis"], 50000.0)
		self.assertEqual(by_isin["INF966L01887"]["market_value"], 43946.88)

	def test_audit_batch_critical_regressions(self):
		from types import SimpleNamespace
		from unittest.mock import MagicMock, patch
		import frappe
		import family_erp.api.portal as portal_mod
		from family_erp.api.portal_common import parse_json_dict, resolve_portal_company
		from family_erp.tasks.email_statements import _normalize_table_rows, _parse_amount_val
		from family_erp.tasks.parsers.cams import parse_cams_cas_text
		from family_erp.tasks.parsers.gyftr import parse_gyftr_email_vouchers

		# 1. portal.py imports _is_clearing_account_name
		self.assertTrue(portal_mod._is_clearing_account_name("Due from Spouse - FH"))
		self.assertFalse(portal_mod._is_clearing_account_name("HDFC Bank - FH"))

		# 2. parse_json_dict returns {} for non-dict JSON
		self.assertEqual(parse_json_dict("[1,2,3]"), {})
		self.assertEqual(parse_json_dict("123"), {})
		self.assertEqual(parse_json_dict('{"a": 1}'), {"a": 1})

		# 3. resolve_portal_company rejects unauthorized ?company= instead of silent fallback
		def fake_throw(msg, exc=Exception, **kw):
			raise exc(msg)

		with (
			patch.object(frappe, "session", SimpleNamespace(user="a@example.com")),
			patch.object(frappe, "form_dict", {"company": "Other Co"}),
			patch.object(frappe, "get_roles", return_value=["Family Portal User"]),
			patch.object(frappe, "get_all", return_value=["My Co"]),
			patch("family_erp.utils.family_group.get_head_manageable_companies", return_value=[]),
			patch.object(frappe, "db", MagicMock(exists=MagicMock(return_value=True))),
			patch("family_erp.api.portal_common._", side_effect=lambda s: s),
			patch.object(frappe, "throw", side_effect=fake_throw),
		):
			with self.assertRaises(frappe.PermissionError):
				resolve_portal_company()

		# 4. Debit Amount / Withdrawal Amt. headers do NOT invert to Income
		rule = SimpleNamespace(date_format="auto", debit_tx_type="Expense", credit_tx_type="Income")
		matrix = [
			["Date", "Narration", "Withdrawal Amt.", "Deposit Amt."],
			["01/04/2026", "UPI SWIGGY", "500.00", ""],
			["02/04/2026", "SALARY", "", "50000.00"],
		]
		rows = _normalize_table_rows(matrix, rule)
		self.assertEqual(len(rows), 2)
		self.assertEqual(rows[0]["tx_type"], "Expense")
		self.assertEqual(rows[0]["amount"], 500.0)
		self.assertEqual(rows[1]["tx_type"], "Income")
		self.assertEqual(rows[1]["amount"], 50000.0)

		# 5. Glued Dr/Cr suffix parsing
		self.assertEqual(_parse_amount_val("1,200.00Dr"), -1200.0)
		self.assertEqual(_parse_amount_val("500.00CR"), 500.0)

		# 6. CAMS resets PAN/scheme across folios and handles INR Total Cost Value & ARN-
		cas_pages = [
			"\n".join([
				"Folio No: 111 / 1 PAN: ABCDE1234F KYC: OK",
				"ABC-Scheme One (Non-Demat) - ISIN: INF179K01YM7(Advisor: ARN-123456) Registrar : CAMS",
				"Folio No: 222 / 2 KYC: OK",
				"XYZ-Scheme Two (Non-Demat) - ISIN: INF200K01VD3(Advisor: ARN-999999) Registrar : KFINTECH",
				"Closing Unit Balance: 10.000 NAV on 01-Apr-2026: INR 100.00 Total Cost Value: INR 900.00 Market Value on 01-Apr-2026: INR 1,000.00",
			])
		]
		cas_res = parse_cams_cas_text(cas_pages)
		self.assertEqual(len(cas_res["schemes"]), 1)
		self.assertEqual(cas_res["schemes"][0]["pan"], "")
		self.assertEqual(cas_res["schemes"][0]["advisor"], "ARN-999999")
		self.assertEqual(cas_res["schemes"][0]["cost_basis"], 900.0)

		# 7. GyFTR multi-voucher clamps inconsistent discount/paid (no negative amounts)
		body = (
			"Amazon Code XXXX1111 Rs. 1000\n"
			"Swiggy Code YYYY2222 Rs. 1000\n"
			"Discount Rs. 100\n"
			"Amount Paid Rs. 100\n"
		)
		vouchers = parse_gyftr_email_vouchers("Order Confirmed", body)
		self.assertTrue(all(v["amount"] >= 0 for v in vouchers))

	def test_audit_pass2_regressions(self):
		from datetime import date, datetime
		from types import SimpleNamespace
		from family_erp.tasks.email_statements import _mark_contra_staged_rows, _split_ref_tokens
		from family_erp.tasks.parsers.groww import _dmy_to_iso, _num
		from family_erp.tasks.parsers.gyftr import parse_gyftr_email_vouchers
		from family_erp.tasks.parsers.sbi_unipay import parse_sbi_unipay_email
		from family_erp.tasks.parsers.tx_alerts import parse_tx_alert_email
		from family_erp.tasks.sbi_loan_summary import _clean_float
		from family_erp.utils.rules_engine import evaluate_rules

		# 1. GyFTR ignores % discounts and bare year after Paid
		vs = parse_gyftr_email_vouchers(
			"Amazon Gift Card",
			"Denomination Rs. 1000 Discount: 10% Paid 2026",
		)
		self.assertEqual(len(vs), 1)
		self.assertEqual(vs[0]["discount"], 0.0)
		self.assertEqual(vs[0]["amount"], 1000.0)

		# 2. SBI UniPay footer "in case of payment failed" keeps Success status
		up = parse_sbi_unipay_email(
			subject="SBI UniPay Bill Payment Success",
			body=(
				"Biller Name: HDFC Card Transaction Amount: Rs. 5,000.00 "
				"Transaction Date: 01-12-2026 Transaction reference No: UP123456789 "
				"In case of payment failed, amount will be refunded."
			),
		)
		self.assertIsNotNone(up)
		self.assertEqual(up["status"], "Success")

		# 3. tx_alerts ignores policy text "refund of any failed" on a debit alert
		al = parse_tx_alert_email(
			subject="Debit Alert",
			body="Rs. 450.00 debited from a/c XX1234 at SWIGGY on 01-12-2026. For refund of any failed txn contact bank.",
		)
		self.assertIsNotNone(al)
		self.assertEqual(al["tx_type"], "Expense")

		# 4. groww handles datetime/date cells and parenthesized negatives
		self.assertEqual(_dmy_to_iso(datetime(2026, 4, 1, 10, 30)), "2026-04-01")
		self.assertEqual(_dmy_to_iso(date(2026, 4, 2)), "2026-04-02")
		self.assertEqual(_num("(1,234.50)"), -1234.5)

		# 5. sbi_loan_summary parses minus after currency prefix
		self.assertEqual(_clean_float("Rs. -5,000.00"), -5000.0)

		# 6. email_statements _split_ref_tokens preserves spaces inside a ref & _mark_contra scopes by target_account
		self.assertEqual(_split_ref_tokens("REF 123456, UTR999"), ["REF 123456", "UTR999"])
		r1 = SimpleNamespace(stage_status="Pending", reference_no="ORD1", orig_tx_type="Expense", tx_type="Expense", amount=500.0, target_account="Bank A", notes="")
		r2 = SimpleNamespace(stage_status="Pending", reference_no="ORD1", orig_tx_type="Income", tx_type="Income", amount=500.0, target_account="Bank B", notes="")
		_mark_contra_staged_rows([r1, r2])
		self.assertEqual(r1.stage_status, "Pending")
		self.assertEqual(r2.stage_status, "Pending")

		# 7. rules_engine description_is pipe-OR, set_amount rejects inf, skip_transaction halts remaining actions
		rule = {
			"name": "r1",
			"title": "Test",
			"is_active": 1,
			"match_all": 1,
			"stop_processing": 0,
			"triggers": [{"trigger_type": "description_is", "trigger_value": "swiggy | zomato", "negated": 0}],
			"actions": [
				{"action_type": "set_amount", "action_value": "inf"},
				{"action_type": "skip_transaction", "action_value": ""},
				{"action_type": "add_tag", "action_value": "should-not-apply"},
			],
		}
		res = evaluate_rules({"description": "ZOMATO", "amount": 250.0, "tags": []}, rules=[rule])
		self.assertTrue(res["skipped"])
		self.assertEqual(res["payload"]["amount"], 250.0)
		self.assertEqual(res["payload"]["tags"], [])

	def test_dp_holding_parser_and_holdings_sync(self):
		from types import SimpleNamespace
		from unittest.mock import patch
		from family_erp.tasks.parsers.dp_holding import parse_dp_holding_text
		from family_erp.tasks.holdings_sync import (
			_infer_holder,
			_resolve_linked_account,
			is_holdings_rule,
			upsert_holdings_snapshot,
		)

		sample_dp = "\n".join([
			"INDUSIND SECURITIES LIMITED",
			"Bo ID 13040000 00000001 Status Active",
			"Name TEST INVESTOR",
			"Holding Statement As on Date 29-Dec-2026",
			"SAMPLE STOCK LTD INE001A01001",
			"10 10 0 0 0 0 0 0 0",
			"Value (Rs.) : 12500.50",
			"Total Value of Holding (Prices as on 29-Dec-2026) Rs.12500.50",
		])
		parsed = parse_dp_holding_text(sample_dp)
		self.assertIsNotNone(parsed)
		self.assertEqual(parsed["bo_id"], "1304000000000001")
		self.assertEqual(parsed["as_on_date"], "2026-12-29")
		self.assertEqual(parsed["total_value"], 12500.5)
		self.assertEqual(len(parsed["holdings"]), 1)
		self.assertEqual(parsed["holdings"][0]["isin"], "INE001A01001")
		self.assertEqual(parsed["holdings"][0]["units"], 10.0)
		self.assertAlmostEqual(parsed["holdings"][0]["rate"], 1250.05)

		self.assertTrue(is_holdings_rule(SimpleNamespace(parser_key="cams_cas")))
		self.assertTrue(is_holdings_rule(SimpleNamespace(parser_key="groww_tchs")))
		self.assertTrue(is_holdings_rule(SimpleNamespace(parser_key="dp_holding")))
		self.assertFalse(is_holdings_rule(SimpleNamespace(parser_key="hdfc_bank")))

		r_cams = SimpleNamespace(rule_name="CAMS CAS (Alice)", target_account="Inv - Alice MFs")
		self.assertEqual(_infer_holder(r_cams), "Alice")
		self.assertEqual(
			_resolve_linked_account(r_cams, {"demat": "Inv - Alice Demat", "non-demat": "Inv - Alice MFs"}, mode="Demat"),
			"Inv - Alice Demat",
		)

		store = [
			{
				"id": "h1",
				"name": "Existing MF",
				"asset_class": "Mutual Fund",
				"holder": "Alice",
				"isin": "INF001A01001",
				"cost_basis": 10000.0,
				"current_value": 12000.0,
				"units": 100.0,
				"updated_on": "2026-12-28",
				"linked_account": "Inv - Alice MFs",
			}
		]

		def fake_locked_update(_key, fn, default=list):
			return fn(store)

		with patch("family_erp.api.portal_common.locked_update_default_json", side_effect=fake_locked_update):
			# Older snapshot must NOT overwrite newer market value/units
			st1 = upsert_holdings_snapshot(
				"Demo Co",
				[{"isin": "INF001A01001", "name": "Existing MF", "units": 90.0, "current_value": 9500.0, "cost_basis": 9000.0}],
				holder="Alice",
				as_on_date="2026-03-31",
			)
			self.assertEqual(st1["skipped_stale"], 1)
			self.assertEqual(store[0]["current_value"], 12000.0)
			# Newer snapshot without cost_basis must preserve existing cost_basis
			st2 = upsert_holdings_snapshot(
				"Demo Co",
				[{"isin": "INF001A01001", "name": "Existing MF", "units": 100.0, "current_value": 12500.0, "cost_basis": 0.0}],
				holder="Alice",
				as_on_date="2026-12-29",
			)
			self.assertEqual(st2["updated"], 1)
			self.assertEqual(store[0]["current_value"], 12500.0)
			self.assertEqual(store[0]["cost_basis"], 10000.0)

		# Multi-token comma/pipe from_pattern matching (and spoofed suffix still blocked)
		from family_erp.tasks.email_statements import _sender_matches_pattern
		self.assertTrue(_sender_matches_pattern("saba@example.com", "saba@example.com,*indusind*,*reliancemoney*"))
		self.assertTrue(_sender_matches_pattern("noreply@indusind.com", "saba@example.com,*indusind*,*reliancemoney*"))
		self.assertTrue(_sender_matches_pattern("alerts@dbs.com", "*dbs.com|*other*"))
		self.assertFalse(_sender_matches_pattern("bad@evildbs.com", "dbs.com|*other*"))

	def test_portfolio_perf_trailing_returns_and_parsers(self):
		from datetime import date, timedelta
		from family_erp.api.portfolio_perf import (
			_is_non_cash_contra,
			compute_trailing_returns,
			parse_mfapi_history,
			parse_yahoo_history,
		)

		ref = date(2026, 12, 29)
		# Build 400-day linear series: 100.0 at -365d, 110.0 at -182d, 115.0 at -91d, 118.0 at -30d, 119.0 at -1d, 120.0 at ref
		series = [
			(ref - timedelta(days=366), 100.0),
			(ref - timedelta(days=183), 110.0),
			(ref - timedelta(days=92), 115.0),
			(ref - timedelta(days=31), 118.0),
			(ref - timedelta(days=1), 119.0),
			(ref, 120.0),
		]
		res = compute_trailing_returns(series, units=50.0, ref_date=ref)
		self.assertIsNotNone(res)
		self.assertAlmostEqual(res["d1_pct"], 0.84, places=2)
		self.assertAlmostEqual(res["d1_val"], 50.0, places=2)
		self.assertAlmostEqual(res["m1_pct"], ((120.0 - 118.0) / 118.0) * 100.0, places=1)
		self.assertAlmostEqual(res["m3_pct"], ((120.0 - 115.0) / 115.0) * 100.0, places=1)
		self.assertAlmostEqual(res["m6_pct"], ((120.0 - 110.0) / 110.0) * 100.0, places=1)
		self.assertAlmostEqual(res["y1_pct"], 20.0, places=2)
		self.assertIsNone(res["y3_pct"])
		self.assertIsNone(res["y3_cagr_pct"])

		mf = parse_mfapi_history({"data": [{"date": "29-12-2026", "nav": "120.5"}, {"date": "28-12-2026", "nav": "119.5"}]})
		self.assertEqual(len(mf), 2)
		self.assertEqual(mf[0][0], date(2026, 12, 28))
		self.assertEqual(mf[1][1], 120.5)

		yh = parse_yahoo_history({
			"chart": {"result": [{"timestamp": [1766880000, 1766966400], "indicators": {"quote": [{"close": [250.0, 255.0]}]}}]}
		})
		self.assertEqual(len(yh), 2)
		self.assertEqual(yh[-1][1], 255.0)

		self.assertTrue(_is_non_cash_contra("Investment Revaluation - FH"))
		self.assertTrue(_is_non_cash_contra("Dividend Income - FH"))
		self.assertFalse(_is_non_cash_contra("Bank - HDFC Ibbu - FH"))

	def test_advisory_technicals_and_optimal_cash(self):
		from datetime import date, timedelta
		from family_erp.api.portfolio_perf import compute_trailing_returns
		from family_erp.api.advisory import _evaluate_cash_position, _is_non_equity_mf

		ref = date(2026, 12, 29)
		# 260 points dropping from 200 to 120 (-40% off 52W high, well below 200-DMA)
		pts = [(ref - timedelta(days=260 - i), 200.0 if i < 60 else 150.0) for i in range(259)]
		pts.append((ref, 120.0))
		stats = compute_trailing_returns(pts, ref_date=ref)
		self.assertEqual(stats["high_52w"], 200.0)
		self.assertEqual(stats["drawdown_52w_pct"], -40.0)
		self.assertIsNotNone(stats["sma_200"])
		self.assertLess(stats["below_dma200_pct"], -15.0)

		self.assertTrue(_is_non_equity_mf("HDFC ARBFD WH PL DGR"))
		self.assertTrue(_is_non_equity_mf("quant Overnight Dir Gr"))
		self.assertFalse(_is_non_equity_mf("HDFC Flexi Cap Dir Gr"))

		excess = _evaluate_cash_position(total_bank=800000, liquid_mf_val=1000000, avg_monthly_exp=150000, cc_owed=50000)
		self.assertEqual(excess["gross_bank"], 800000.0)
		self.assertEqual(excess["bank"], 750000.0)
		self.assertEqual(excess["op_target"], 300000.0)
		self.assertEqual(excess["excess_bank"], 450000.0)
		self.assertEqual(excess["em_shortfall"], 0.0)
		self.assertGreater(excess["est_annual_upside"], 0)

		low = _evaluate_cash_position(total_bank=100000, liquid_mf_val=200000, avg_monthly_exp=150000)
		self.assertEqual(low["bank_shortfall"], 50000.0)
		self.assertEqual(low["em_shortfall"], 600000.0)

	def test_eml_unpack_regular_plan_and_advisory_settings(self):
		from email.message import EmailMessage
		from family_erp.tasks.email_statements import _unpack_eml_attachments
		from family_erp.api.advisory import _clamp_advisory_settings, _evaluate_cash_position, _is_regular_mf_plan
		from family_erp.api.portfolio_perf import compute_trailing_returns
		from datetime import date, timedelta

		# Nested .eml containing a PDF and an ignored PNG
		em = EmailMessage()
		em["Subject"] = "Nested Groww"
		em.set_content("body")
		em.add_attachment(b"%PDF-1.4 sample", maintype="application", subtype="pdf", filename="tchs_demo.pdf")
		em.add_attachment(b"\x89PNG", maintype="image", subtype="png", filename="logo.png")
		extracted = _unpack_eml_attachments("bundle.eml", em.as_bytes())
		self.assertEqual([x["filename"] for x in extracted], ["tchs_demo.pdf"])

		# Regular vs Direct MF plan detector
		self.assertTrue(_is_regular_mf_plan("HDFC Flexi Cap Regular Plan Growth"))
		self.assertFalse(_is_regular_mf_plan("HDFC Flexi Cap Direct Growth"))
		self.assertFalse(_is_regular_mf_plan("HDFC ARBFD WH PL DGR"))
		self.assertFalse(_is_regular_mf_plan("SBI AF DP GR"))

		# Configurable advisory settings clamping + cash override
		cfg = _clamp_advisory_settings({"op_min_months": 0.1, "op_target_months": 3.0, "op_max_months": 2.0, "emergency_months": 9.0})
		self.assertEqual(cfg["op_min_months"], 0.5)
		self.assertEqual(cfg["op_max_months"], 3.0)
		pos = _evaluate_cash_position(500000, 100000, 100000, cfg=cfg)
		self.assertEqual(pos["op_target"], 300000.0)
		self.assertEqual(pos["em_target"], 900000.0)

		# Volatility & max 1Y drawdown populated on 25+ daily points
		ref = date(2026, 12, 29)
		pts = [(ref - timedelta(days=40 - i), 100.0 + (i % 5) * 2.0) for i in range(40)]
		stats = compute_trailing_returns(pts, ref_date=ref)
		self.assertIsNotNone(stats["vol_1y_pct"])
		self.assertLessEqual(stats["max_dd_1y_pct"], 0.0)

	def test_rebalance_plan_and_cost_basis_csv_parser(self):
		from family_erp.api.portfolio_perf import (
			classify_rebalance_bucket,
			compute_rebalance_plan,
			parse_cost_basis_rows,
		)

		holdings = [
			{"name": "HDFC Flexi Cap Dir Gr", "asset_class": "Mutual Fund", "current_value": 500000},
			{"name": "HDFC ARBFD WH PL DGR", "asset_class": "Mutual Fund", "current_value": 400000},
			{"name": "HDFC G ETF FOF DP GR", "asset_class": "Mutual Fund", "current_value": 100000},
		]
		self.assertEqual(classify_rebalance_bucket(holdings[0]), "Equity")
		self.assertEqual(classify_rebalance_bucket(holdings[1]), "Debt & Arbitrage")
		self.assertEqual(classify_rebalance_bucket(holdings[2]), "Gold")

		plan = compute_rebalance_plan(holdings, {"Equity": 60, "Debt & Arbitrage": 30, "Gold": 10})
		by_b = {r["bucket"]: r for r in plan["rows"]}
		self.assertEqual(by_b["Equity"]["delta"], 100000.0)
		self.assertEqual(by_b["Debt & Arbitrage"]["delta"], -100000.0)
		self.assertEqual(by_b["Gold"]["delta"], 0.0)

		csv_txt = "ISIN,Symbol,Avg Price,Qty\nINE044A01036,SUNPHARMA,1200.50,10\nINE213A01029,ONGC,200,5"
		parsed = parse_cost_basis_rows(csv_txt)
		self.assertEqual(len(parsed), 2)
		self.assertEqual(parsed[0]["cost_basis"], 12005.0)
		self.assertEqual(parsed[1]["cost_basis"], 1000.0)

	def test_statement_watchdog_overdue_rules(self):
		from datetime import date
		from family_erp.api.advisory import _classify_overdue_rules

		rows = [
			{"name": "Recent Bank", "parser_key": "auto", "last_rx": "2026-12-20"},
			{"name": "Old Bank", "parser_key": "auto", "last_rx": "2026-10-01"},
			{"name": "Very Old Bank", "parser_key": "auto", "last_rx": "2026-08-10"},
			{"name": "New Holdings Rule", "parser_key": "cams_cas", "last_rx": "2026-08-01"},
			{"name": "Never Received", "parser_key": "auto", "last_rx": None},
		]
		overdue = _classify_overdue_rules(rows, date(2026, 12, 29), stale_days=40)
		self.assertEqual([x[0] for x in overdue], ["Very Old Bank", "Old Bank"])
		self.assertEqual(overdue[0][2], 141)
		self.assertEqual(overdue[1][2], 89)

	def test_fresh_audit_regressions(self):
		from datetime import date, datetime
		from unittest.mock import patch
		from family_erp.api.advisory import _evaluate_cash_position
		from family_erp.api.portfolio_perf import _to_date, parse_cost_basis_rows, parse_mfapi_history
		from family_erp.tasks.email_statements import _sender_matches_pattern
		from family_erp.tasks.holdings_sync import _password_candidates, upsert_holdings_snapshot

		# _to_date converts datetime -> date (prevents TypeError date <= datetime)
		self.assertIs(type(_to_date(datetime(2026, 12, 29, 10, 30))), date)
		self.assertEqual(_to_date(datetime(2026, 12, 29, 10, 30)), date(2026, 12, 29))

		# parse_mfapi_history deduplicates repeated dates
		mf = parse_mfapi_history({"data": [{"date": "29-12-2026", "nav": "100"}, {"date": "29-12-2026", "nav": "102"}]})
		self.assertEqual(len(mf), 1)
		self.assertEqual(mf[0][1], 102.0)

		# parse_cost_basis_rows strips BOM & currency prefix ("Rs. 1,250.50")
		rows = parse_cost_basis_rows("\ufeffISIN,Symbol,Buy Value\nINE044A01036,SUNPHARMA,\"Rs. 1,250.50\"")
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["cost_basis"], 1250.5)

		# Negative net free cash is NOT clamped to 0 (preserves exact shortfall)
		neg = _evaluate_cash_position(total_bank=20000, liquid_mf_val=0, avg_monthly_exp=100000, cc_owed=50000)
		self.assertEqual(neg["bank"], -30000.0)
		self.assertEqual(neg["bank_shortfall"], 130000.0)

		# Multi-folio aggregation & empty-holder safety
		store = [{"id": "h1", "isin": "INF111A01001", "holder": "Bob", "units": 10.0, "current_value": 1000.0, "cost_basis": 800.0, "updated_on": "2026-12-01", "linked_account": "Inv - Bob"}]
		with patch("family_erp.api.portal_common.locked_update_default_json", side_effect=lambda _k, fn, default=list: fn(store)):
			upsert_holdings_snapshot(
				"Demo Co",
				[
					{"isin": "INF111A01001", "name": "Fund X", "units": 5.0, "current_value": 500.0, "cost_basis": 400.0, "linked_account": "Inv - Alice"},
					{"isin": "INF111A01001", "name": "Fund X", "units": 7.0, "current_value": 700.0, "cost_basis": 600.0, "linked_account": "Inv - Alice"},
				],
				holder="Alice",
				as_on_date="2026-12-29",
			)
		self.assertEqual(len(store), 2)
		alice = next(h for h in store if h["holder"] == "Alice")
		self.assertEqual(alice["units"], 12.0)
		self.assertEqual(alice["current_value"], 1200.0)
		self.assertEqual(alice["cost_basis"], 1000.0)

		# Full unsplit password containing comma is preserved as candidate
		cands = _password_candidates({"pdf_password": "ab,cd"})
		self.assertIn("ab,cd", cands)

		# Wildcard sender boundary blocks evil suffix/prefix
		self.assertFalse(_sender_matches_pattern("attacker@evil-hdfcbank.net", "*hdfcbank.net"))
		self.assertTrue(_sender_matches_pattern("alerts@hdfcbank.net", "*hdfcbank.net"))
		self.assertTrue(_sender_matches_pattern("alerts@sub.hdfcbank.net", "@hdfcbank.net"))
		self.assertFalse(_sender_matches_pattern("bad@evildomain.com", "domain.com"))
