# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import unittest

from family_erp.tasks.sbi_loan_summary import (
    is_sbi_loan_statement_text,
    parse_sbi_loan_summary,
)

SAMPLE_SBI_LOAN_TEXT = """
As on 26-12-2026 Welcome:
Account Summary
STATEMENT OF ACCOUNT
State Bank of India
Branch Code : 99999
Branch Email : sbi.99999@example.com
Date of Statement : 26-12-2026
IFSC Code : SBIN0099999
Sanctioned Amount : 76,74,000.00
CIF NO : 00000000001
Outstanding Amount : 72,73,760.00
Account No : 12345678901
Rate of Interest : 8.00% Product : Home Loan
Loan Term : 300 Months Currency : INR
Account : Open
Remaining Tenure : 275 Months
Ownership : OWN & JOIN
EMI : 58,967.00
Account open Date : 24-11-2024
Statement :24-11-2024 to 26-12-2026
15/12/2026 15/12/2026 RATE CHANGED FM 7.500% TO
- -
8.000%
15/10/2026 15/10/2026 RATE CHANGED FM 7.250% TO
- -
7.500%
"""


class TestSbiLoanSummary(unittest.TestCase):
    def test_detects_sbi_loan_statement(self):
        self.assertTrue(is_sbi_loan_statement_text(SAMPLE_SBI_LOAN_TEXT))
        self.assertFalse(is_sbi_loan_statement_text("HDFC Bank Savings Statement"))

    def test_parses_header_and_rate_changes(self):
        res = parse_sbi_loan_summary(SAMPLE_SBI_LOAN_TEXT)
        self.assertEqual(res["account_no"], "12345678901")
        self.assertEqual(res["account_suffix"], "8901")
        self.assertEqual(res["as_on_date"], "2026-12-26")
        self.assertAlmostEqual(res["sanctioned_amount"], 7674000.0)
        self.assertAlmostEqual(res["outstanding_amount"], 7273760.0)
        self.assertAlmostEqual(res["annual_rate"], 8.0)
        self.assertEqual(res["loan_term_months"], 300)
        self.assertEqual(res["remaining_tenure_months"], 275)
        self.assertAlmostEqual(res["bank_emi"], 58967.0)
        self.assertEqual(res["open_date"], "2024-11-24")
        self.assertEqual(res["ifsc"], "SBIN0099999")
        self.assertEqual(res["branch_code"], "99999")
        self.assertEqual(res["branch_email"], "sbi.99999@example.com")
        self.assertEqual(res["statement_from"], "2024-11-24")
        self.assertEqual(res["statement_to"], "2026-12-26")
        self.assertEqual(len(res["rate_changes"]), 2)
        self.assertEqual(res["rate_changes"][0], {"date": "2026-12-15", "from_rate": 7.5, "to_rate": 8.0})
        self.assertEqual(res["rate_changes"][1], {"date": "2026-10-15", "from_rate": 7.25, "to_rate": 7.5})

    def test_rejects_path_traversal_and_invalid_dates(self):
        from unittest.mock import patch
        from family_erp.tasks.sbi_loan_summary import _dmy_to_iso, _resolve_local_path

        self.assertEqual(_dmy_to_iso("31/02/2026"), "")
        self.assertEqual(_dmy_to_iso("26-12-2026"), "2026-12-26")

        with patch("frappe.get_site_path", side_effect=lambda *parts: "/srv/site" + ("/" + "/".join(parts) if parts else "")):
            self.assertEqual(_resolve_local_path("/etc/passwd"), "")
            self.assertEqual(_resolve_local_path("../../etc/passwd"), "")


if __name__ == "__main__":
    unittest.main()
