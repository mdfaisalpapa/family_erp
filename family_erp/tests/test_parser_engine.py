# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Unit tests for the declarative JSON statement parser engine & Stage 1 CC configs."""

from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from family_erp.tasks.parsers import engine, indian_banks as ib


def _fake_parse_amount(s):
	try:
		return float(str(s).replace(",", "").strip())
	except Exception:
		return None


def _fake_parse_date(raw, fmt="auto"):
	for f in ("%d %b %y", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y"):
		try:
			return datetime.strptime(raw.strip(), f).date().isoformat()
		except Exception:
			pass
	raise ValueError(raw)


def _fake_detect_suffix(page_txt, keys=None):
	for k in keys or []:
		if k in page_txt:
			return k
	return None


def _fake_helpers(section_filter="All"):
	return (
		lambda s: s,
		_fake_detect_suffix,
		lambda r: section_filter,
		lambda item: "fee" in (item.get("narration") or "").lower() or "interest" in (item.get("narration") or "").lower(),
		_fake_parse_amount,
		_fake_parse_date,
		lambda *a, **kw: None,
	)


class TestParserEngine(unittest.TestCase):
	def setUp(self):
		self.rule = SimpleNamespace(
			date_format="auto",
			debit_tx_type="Expense",
			credit_tx_type="Income",
			section_filter="All",
		)

	def test_stage1_configs_registered(self):
		keys = engine.list_parser_configs()
		for expected in ("sbi_cc", "au_cc", "kotak_cc", "sc_cc", "dbs_cc"):
			self.assertIn(expected, keys)
			cfg = engine.load_parser_config(expected)
			self.assertEqual(cfg["key"], expected)

	def test_sbi_cc_wrapper(self):
		pages = [
			"Card ending 4321\n"
			"05 Dec 26 AMAZON PAY INDIA ABC123456789012345 1,299.50 D\n"
			"06 Dec 26 PAYMENT RECEIVED 10,000.00 C\n"
		]
		meta = {}
		with patch.object(ib, "_helpers", return_value=_fake_helpers()):
			rows = ib._extract_sbi_cc_rows(
				pages,
				self.rule,
				{"4321": {"target_account": "CC - SBI", "default_counter_account": "Bank - SBI"}},
				meta=meta,
			)
		self.assertEqual(len(rows), 2)
		self.assertEqual(rows[0]["tx_date"], "2026-12-05")
		self.assertEqual(rows[0]["tx_type"], "Expense")
		self.assertEqual(rows[0]["amount"], 1299.5)
		self.assertEqual(rows[0]["reference_no"], "ABC123456789012345")
		self.assertEqual(rows[0]["target_account"], "CC - SBI")
		self.assertEqual(rows[1]["tx_type"], "Income")
		self.assertEqual(meta["detected_suffixes"], ["4321"])

	def test_au_cc_multiline_block(self):
		pages = [
			"Card 9876\nYour Transactions\n"
			"SWIGGY BANGALORE\n07 ₹450.00\nDec 26 Dr\n"
			"BBPS PAYMENT RECEIVED\n08 +₹5,000.00\nDec 26 Cr\n"
			"Reward Points Summary\n"
		]
		meta = {}
		with patch.object(ib, "_helpers", return_value=_fake_helpers()):
			rows = ib._extract_au_cc_rows(pages, self.rule, {"9876": {"target_account": "CC - AU"}}, meta=meta)
		self.assertEqual(len(rows), 2)
		self.assertEqual(rows[0]["amount"], 450.0)
		self.assertEqual(rows[0]["tx_type"], "Expense")
		self.assertEqual(rows[1]["amount"], 5000.0)
		self.assertEqual(rows[1]["tx_type"], "Income")

	def test_kotak_cc_sections(self):
		pages = [
			"Card 5555\nPAYMENTS AND OTHER CREDITS\n"
			"02-Dec-2026 NEFT PAYMENT TXN9999999999999999 8,500.00\n"
			"PURCHASES MADE IN THIS CYCLE\n"
			"03-Dec-2026 ZOMATO ORDER 625.25\n"
			"04-Dec-2026 REFUND ORDER 120.00 Cr\n"
			"Need quick access?\n"
		]
		with patch.object(ib, "_helpers", return_value=_fake_helpers()):
			rows = ib._extract_kotak_cc_rows(pages, self.rule, {"5555": {"target_account": "CC - Kotak"}})
		self.assertEqual([r["tx_type"] for r in rows], ["Income", "Expense", "Income"])
		self.assertEqual(rows[0]["reference_no"], "TXN9999999999999999")

	def test_sc_cc_billdesk_and_continuation(self):
		pages = [
			"Standard Chartered Super Value Mastercard 524361XXXXXX1111\n"
			"Date Description Amount (INR)\n"
			"051226 UBER INDIA 123456789012345 10 000 340.50\nCHENNAI\n"
			"061226 BD12345 - BILL DESK PAYMENT 4,000.00\n"
			"071226 AMAZON REFUND 200.00 CR\n"
			"Rewards Points Summary\n"
		]
		meta = {}
		with patch.object(ib, "_helpers", return_value=_fake_helpers()):
			rows = ib._extract_sc_cc_rows(pages, self.rule, {"1111": {"target_account": "CC - SC"}}, meta=meta)
		self.assertEqual(len(rows), 3)
		self.assertIn("CHENNAI", rows[0]["narration"])
		self.assertEqual(rows[1]["tx_type"], "Income")
		self.assertTrue(rows[1]["narration"].startswith("BD12345 - "))
		self.assertEqual(meta["detected_suffixes"], ["1111"])

	def test_dbs_cc_multiline_append_and_interest_filter(self):
		pages = [
			"Card 7777\nDownload Now banner before table\n"
			"Domestic Transactions\n"
			"05-12-2026 REF12345 BIGBASKET RETAIL 1,450.75 Dr\nBANGALORE IN\n"
			"06-12-2026 LATE FEE CHARGE 500.00 Dr\n"
			"Never share your card\n"
		]
		with patch.object(ib, "_helpers", return_value=_fake_helpers()):
			rows = ib._extract_dbs_cc_rows(pages, self.rule, {"7777": {"target_account": "CC - DBS"}})
		self.assertEqual(len(rows), 2)
		self.assertIn("BANGALORE IN", rows[0]["narration"])

		with patch.object(ib, "_helpers", return_value=_fake_helpers(section_filter="Interest & Charges Only")):
			fee_rows = ib._extract_dbs_cc_rows(pages, self.rule, {"7777": {"target_account": "CC - DBS"}})
		self.assertEqual(len(fee_rows), 1)
		self.assertEqual(fee_rows[0]["amount"], 500.0)

	def test_stage3_configs_and_wrappers(self):
		keys = engine.list_parser_configs()
		for expected in ("axis_cc", "hdfc_cc_pdf", "hdfc_bank", "canara_bank"):
			self.assertIn(expected, keys)

		axis_pages = [
			"Card No: 518912******4455\nDate Transaction Details Amount\n"
			"05/12/2026 SWIGGY ORDER 420.50 Dr\nBANGALORE\n"
			"06/12/2026 BBPS PAYMENT RECEIVED - BBPS123456 5,000.00 Cr\n**** End of Statement\n"
		]
		hdfc_cc_pages = [
			"Card 6677\n"
			"05/12/2026| 14:22 AMAZON PAY INDIA (Ref# REF999) C 1,250.00 123\n"
			"06/12/2026| 09:10 BPPY PYMT RECEIPT + C 5,000.00 123\n"
		]
		hdfc_bank_pages = [
			"Account 1234\nTxn Date Description Withdrawals Deposits Closing Balance\n"
			"05/12/2026 UPI-ZOMATO Ref UTR123 Value Dt 05/12/2026 450.00 - 10,550.00\n"
			"06/12/2026 NEFT SALARY 25,000.00 35,550.00\nSummary\n"
		]
		canara_pages = [
			"Account 8899\nOpening Balance 10,000.00 Cr\nUPI PAYMENT\n"
			"05-Dec-2026 GROCERIES 500.00 9,500.00 Cr\n"
			"06-Dec-2026 INTEREST CREDIT 250.00 9,750.00 Cr\nClosing Balance: 9,750.00 Cr\n"
		]
		with (
			patch.object(ib, "_helpers", return_value=_fake_helpers()),
			patch.object(ib, "_extract_hdfc_infinia_reward_row", return_value=None),
		):
			r_axis = ib._extract_axis_cc_rows(axis_pages, self.rule, {"4455": {"target_account": "CC - Axis"}})
			self.assertEqual([r["reference_no"] for r in r_axis], ["", "BBPS123456"])
			self.assertIn("BANGALORE", r_axis[0]["narration"])

			r_hdfc_cc = ib._extract_hdfc_cc_rows(hdfc_cc_pages, self.rule, {"6677": {"target_account": "CC - HDFC"}})
			self.assertEqual([r["tx_type"] for r in r_hdfc_cc], ["Expense", "Income"])
			self.assertEqual(r_hdfc_cc[0]["reference_no"], "REF999")

			r_hdfc_bk = ib._extract_hdfc_bank_rows(hdfc_bank_pages, self.rule, {"1234": {"target_account": "Bank - HDFC"}})
			self.assertEqual([r["tx_type"] for r in r_hdfc_bk], ["Expense", "Income"])
			self.assertEqual(r_hdfc_bk[0]["reference_no"], "UTR123")

			r_can = ib._extract_canara_bank_rows(canara_pages, self.rule, {"8899": {"target_account": "Bank - Canara"}})
			self.assertEqual([r["tx_type"] for r in r_can], ["Expense", "Income"])
			self.assertIn("UPI PAYMENT", r_can[0]["narration"])

	def test_cc_meta_from_config(self):
		pages = [
			"Statement Date: 12 Dec, 2026\nPayment Due Date: 01 Jan, 2027\nTotal Amount Due: ₹12,345.67\n"
		]
		m = ib.extract_cc_statement_meta(pages)
		self.assertEqual(
			m,
			{"statement_date": "2026-12-12", "due_date": "2027-01-01", "total_amount_due": 12345.67},
		)

	def test_validate_parser_config_and_redos_guard(self):
		# All built-in configs must pass validation
		for key in engine.list_parser_configs():
			ok, errs = engine.validate_parser_config(engine.load_parser_config(key))
			self.assertTrue(ok, f"{key} failed validation: {errs}")

		# Reject unsupported mode
		ok, errs = engine.validate_parser_config({"mode": "eval_python", "line_regex": "^.*$"})
		self.assertFalse(ok)
		self.assertTrue(any("mode" in e.lower() for e in errs))

		# Reject invalid regex syntax
		ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_regex": "(unclosed"})
		self.assertFalse(ok)
		self.assertTrue(any("compile" in e.lower() for e in errs))

		# Reject ReDoS nested quantifier, bounded repeat, and overlapping repeated alternation
		for bad_rx in (r"^(a+)+$", r"^(\w+){1,20}$", r"^(a|a)+$"):
			ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_regex": bad_rx})
			self.assertFalse(ok, f"Expected ReDoS reject for {bad_rx}")
			self.assertTrue(any("redos" in e.lower() for e in errs))

		# Do not false-positive on literal + inside character class
		ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_regex": r"^([a+b])+\s+(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<amt>\d+\.\d{2})$"})
		self.assertTrue(ok, f"Unexpected reject: {errs}")

		# Reject post_hook on untrusted custom templates
		ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_regex": r"^.*$", "post_hook": "hdfc_infinia_rewards"}, allow_post_hook=False)
		self.assertFalse(ok)
		self.assertTrue(any("post_hook" in e.lower() for e in errs))

		# Reject malformed date_template or unknown placeholder
		ok, errs = engine.validate_parser_config({
			"mode": "multiline_block",
			"block_regexes": [r"^(?P<day>\d{2})\s+(?P<amt>\d+\.\d{2})$"],
			"date_template": "{day:999999}",
		})
		self.assertFalse(ok)
		ok, errs = engine.validate_parser_config({
			"mode": "multiline_block",
			"block_regexes": [r"^(?P<day>\d{2})\s+(?P<amt>\d+\.\d{2})$"],
			"date_template": "{missing_grp}",
		})
		self.assertFalse(ok)

		# Reject out-of-bounds card_no_group and non-list line_patterns
		ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_regex": r"^.*$", "card_no_regex": r"CARD (\d{4})", "card_no_group": 2})
		self.assertFalse(ok)
		ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_patterns": "not-a-list"})
		self.assertFalse(ok)

		# Internal _-prefixed configs skip DB lookup
		with patch.object(engine, "_load_db_template_config") as mock_db:
			engine.load_parser_config("_cc_meta")
			mock_db.assert_not_called()

		# Accept clean custom bank config and run it end-to-end
		custom_cfg = {
			"key": "icici_cc_demo",
			"mode": "line_regex",
			"regex_flags": ["IGNORECASE"],
			"try_rule_date_format": False,
			"date_formats": ["%d/%m/%Y"],
			"line_regex": r"^(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<body>.+?)\s+(?P<amt>[0-9,]+\.\d{2})\s+(?P<dc>Dr|Cr)$",
			"credit_tokens": ["CR"],
		}
		ok, errs = engine.validate_parser_config(custom_cfg)
		self.assertTrue(ok, errs)
		rows = engine.extract_rows_with_config(
			["01/12/2026 COFFEE SHOP 250.00 Dr\n02/12/2026 CASHBACK 50.00 Cr\n"],
			self.rule,
			{},
			custom_cfg,
			helpers=_fake_helpers(),
		)
		self.assertEqual([(r["tx_date"], r["tx_type"], r["amount"]) for r in rows], [("2026-12-01", "Expense", 250.0), ("2026-12-02", "Income", 50.0)])

	def test_pass2_engine_hardening(self):
		# Nested parens & 3-branch repeated alternation ReDoS detection
		for bad_rx in (r"^((a+)b)+$", r"^(?:a|b|a)+$", r"^(a{1,})+$"):
			ok, errs = engine.validate_parser_config({"mode": "line_regex", "line_regex": bad_rx})
			self.assertFalse(ok, f"Expected ReDoS reject for {bad_rx}")
			self.assertTrue(any("redos" in e.lower() for e in errs))

		# Non-string mode/post_hook and non-list stop_prefixes rejected
		ok, _ = engine.validate_parser_config({"mode": 123, "line_regex": "^.*$"})
		self.assertFalse(ok)
		ok, _ = engine.validate_parser_config({"mode": "line_regex", "line_regex": "^.*$", "post_hook": 42})
		self.assertFalse(ok)
		ok, _ = engine.validate_parser_config({"mode": "line_regex", "line_regex": "^.*$", "stop_prefixes": "TOTAL"})
		self.assertFalse(ok)

		# Empty known_groups in multiline_block still rejects unknown date_template placeholders
		ok, _ = engine.validate_parser_config({
			"mode": "multiline_block",
			"block_regexes": [r"^\d+$"],
			"date_template": "{ghost}",
		})
		self.assertFalse(ok)

		# Path traversal blocked in load_parser_config / has_parser_config
		self.assertFalse(engine.has_parser_config("../__init__"))
		with self.assertRaises(FileNotFoundError):
			engine.load_parser_config("../../hooks")

		# Same-day descending running_balance resolved using opening_bal
		cfg = {
			"mode": "running_balance",
			"try_rule_date_format": False,
			"date_formats": ["%d-%b-%Y"],
			"opening_balance_prefix": "OPENING BALANCE ",
			"opening_balance_regex": r"([\d,]+\.\d{2})",
			"pending_narration_before": False,
			"reverse_if_descending": True,
			"line_patterns": [{"kind": "single", "regex": r"^(?P<date>\d{2}-[A-Za-z]{3}-\d{4})\s+(?P<body>.*?)\s+(?P<amt>[\d,]+\.\d{2})\s+(?P<bal>[\d,]+\.\d{2})$"}],
		}
		pages = [
			"Opening Balance 1,000.00\n"
			"05-Dec-2026 SECOND 200.00 1,100.00\n"
			"05-Dec-2026 FIRST 100.00 900.00\n"
		]
		rows = engine.extract_rows_with_config(pages, self.rule, {}, cfg, helpers=_fake_helpers())
		self.assertEqual([(r["narration"], r["tx_type"]) for r in rows], [("FIRST", "Expense"), ("SECOND", "Income")])


if __name__ == "__main__":
	unittest.main()
