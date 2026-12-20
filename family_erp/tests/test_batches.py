# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Unit tests covering pure helper logic in planning, strategic, tier2, and tier3 modules."""

import unittest

from family_erp.api.planning import normalize_merchant
from family_erp.api.strategic import _classify_tax_bucket, _parse_fy
from family_erp.api.tier2 import _calc_emi_metrics
from family_erp.api.tier3 import _extract_receipt_fields


class TestBatchesPureLogic(unittest.TestCase):
	def test_parse_fy_handles_prefix(self):
		self.assertEqual(_parse_fy("FY 2024-25"), ("FY 2024-25", "2024-04-01", "2025-03-31"))
		self.assertEqual(_parse_fy("FY 2025-26"), ("FY 2025-26", "2025-04-01", "2026-03-31"))
		self.assertEqual(_parse_fy("2023-24"), ("FY 2023-24", "2023-04-01", "2024-03-31"))

	def test_classify_tax_bucket(self):
		self.assertEqual(_classify_tax_bucket("LIC Premium Renewal", "Expense"), "80C")
		self.assertEqual(_classify_tax_bucket("Star Health Mediclaim", "Expense"), "80D")
		self.assertEqual(_classify_tax_bucket("NPS Tier 1 Contribution", "Expense"), "80CCD(1B)")
		self.assertEqual(_classify_tax_bucket("Home Loan Interest Paid", "Expense"), "24(b)")
		self.assertEqual(_classify_tax_bucket("GCC Property Tax", "Expense"), "MUNICIPAL_TAX")
		self.assertEqual(_classify_tax_bucket("Rental Income - Taisha", "Income"), "RENT_INCOME")
		self.assertEqual(_classify_tax_bucket("SB Interest Credit", "Income"), "80TTA")

	def test_normalize_merchant(self):
		self.assertEqual(normalize_merchant("UPI/4321987654/SWIGGY/okaxis"), "Swiggy")
		self.assertEqual(normalize_merchant("POS 123456 AMAZON PAY INDIA"), "Amazon")
		self.assertEqual(normalize_merchant("BILLPAY JIOFIBER 9876543210"), "JioFiber")
		self.assertEqual(normalize_merchant("TANGEDCO TNEB 011470291555"), "TNEB")

	def test_calc_emi_metrics_and_prepayment(self):
		base = _calc_emi_metrics(1_000_000, 9.0, None, 120)
		self.assertAlmostEqual(base["emi"], 12667.58, places=1)
		self.assertEqual(base["months_left"], 120)
		self.assertGreater(base["total_interest_left"], 500_000)

		after = _calc_emi_metrics(900_000, 9.0, base["emi"], 120)
		self.assertLess(after["months_left"], base["months_left"])
		self.assertLess(after["total_interest_left"], base["total_interest_left"])

	def test_extract_receipt_fields(self):
		sample = "DMart Supermart\nDate: 19/12/2026\nSubtotal: 2,100.00\nGrand Total: Rs. 2,450.50\nThank you"
		out = _extract_receipt_fields(sample)
		self.assertEqual(out["amount"], 2450.5)
		self.assertEqual(out["date"], "2026-12-19")
		self.assertEqual(out["description"], "DMart Supermart")

	def test_recurring_rule_serializer(self):
		from family_erp.api.recurring_api import _serialize_recurring_rule
		row = {
			"name": "RR-1", "company": "Faisal Household", "rule_name": "Rent",
			"is_active": 1, "tx_type": "Income", "amount": "24500", "tags": "rent, monthly",
			"frequency": "Monthly", "repeat_interval": 0, "repetitions_done": 2,
		}
		out = _serialize_recurring_rule(row)
		self.assertEqual(out["amount"], 24500.0)
		self.assertEqual(out["repeat_interval"], 1)
		self.assertEqual(out["tags"], ["rent", "monthly"])
		self.assertEqual(out["is_active"], 1)


if __name__ == "__main__":
	unittest.main()
