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


if __name__ == "__main__":
	unittest.main()
