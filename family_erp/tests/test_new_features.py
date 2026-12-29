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
				"Transaction reference No.: SB41635555A4FD6AME77 "
				"For any queries please write to us at support.unipay@sbi.co.in."
			),
			to_address="mdfaisalpapa@gmail.com",
		)
		self.assertEqual(ok["status"], "Success")
		self.assertEqual(ok["tx_date"], "2026-12-21")
		self.assertEqual(ok["amount"], 943.0)
		self.assertEqual(ok["biller_name"], "HDFC Credit Card")
		self.assertEqual(ok["reference_no"], "SB41635555A4FD6AME77")

		fail = parse_sbi_unipay_email(
			subject="SBI Unipay - Bill Payment Failure Notification",
			body=(
				"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
				"Your transaction of Rs. 50000 for HDFC Credit Card under reference no. SB416335AB04F973M43A is Failed."
			),
			received_on="2026-12-01",
		)
		self.assertEqual(fail["status"], "Failed")
		self.assertEqual(fail["reference_no"], "SB416335AB04F973M43A")

		banks = ["Bank - SBI Faisal - FH", "Bank - SBI Saba - FH", "Bank - SBI Ibbu - FH"]
		sample_map = {
			"saba.frims@gmail.com": "Bank - SBI Saba",
			"md.ibrahim.bin.faisal@gmail.com": "Bank - SBI Ibbu",
			"faisal": "Bank - SBI Faisal",
		}
		self.assertEqual(match_unipay_from_account(banks, recipient_email="saba.frims@gmail.com", custom_map=sample_map), "Bank - SBI Saba - FH")
		self.assertEqual(match_unipay_from_account(banks, recipient_email="md.ibrahim.bin.faisal@gmail.com", custom_map=sample_map), "Bank - SBI Ibbu - FH")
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
			"From: donotreply.bbps@alerts.sbi.bank.in To: saba.frims@gmail.com "
			"Subject: SBI Unipay - Bill Payment Success notification Date: Wed, 02 Dec 2026 06:46:00 +0530 "
			"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
			"Biller Name: Kotak Mahindra Bank Credit Card Transaction Amount : 13618.44 "
			"Transaction Date : 02-12-2026 06:46:00 AM Transaction reference No.: SB416336BEC650A0M2EB "
			"Best Regards, SBI Unipay "
			"From: donotreply.bbps@alerts.sbi.bank.in To: saba.frims@gmail.com "
			"Subject: SBI Unipay - Bill Payment Failure Notification Date: Wed, 02 Dec 2026 06:22:10 +0530 "
			"Dear Customer, Thank you for choosing SBI UNIPAY Services. "
			"Your transaction of Rs. 13618.44 for Kotak Mahindra Bank Credit Card under reference no. SB416336625EC191M6AB is Failed."
		)
		s_items, f_items = parse_sbi_unipay_attachments([], outer_subject="Bulk", body=inline_bulk)
		self.assertEqual(len(s_items), 1)
		self.assertEqual(s_items[0]["reference_no"], "SB416336BEC650A0M2EB")
		self.assertEqual(s_items[0]["recipient_email"], "saba.frims@gmail.com")
		self.assertEqual(len(f_items), 1)
		self.assertEqual(f_items[0]["reference_no"], "SB416336625EC191M6AB")

	def test_ledger_events_hooks(self):
		from types import SimpleNamespace
		from unittest.mock import MagicMock, patch
		from family_erp.utils import ledger_events

		mock_frappe = MagicMock()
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

		# Wrapped 12-char ISIN across lines (observed in Saba's HDFC SDF statement)
		fake_page = MagicMock()
		fake_page.extract_text.return_value = (
			"BO ID: 1208870097209321\nPAN number: BNUPS4765C\n"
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
		self.assertTrue(is_groww_statement_message(attachments=[{"filename": "tchs_1208870053397810_NOVEMBER.pdf"}]))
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
