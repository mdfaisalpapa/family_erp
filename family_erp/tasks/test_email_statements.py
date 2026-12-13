import unittest
from family_erp.tasks.email_statements import (
    _extract_forwarded_senders,
    _match_rule,
    _normalize_subject,
)


class TestEmailStatements(unittest.TestCase):
    def setUp(self):
        self.rules = [
            {
                "name": "HDFC-CC",
                "from_pattern": "*hdfcbank.net",
                "subject_pattern": "^Credit Card Statement",
                "filename_pattern": "*.pdf",
            },
            {
                "name": "ICICI-SB",
                "from_pattern": "statements@icicibank.com",
                "subject_pattern": "Account Statement",
                "filename_pattern": "*.csv,*.xlsx",
            },
        ]

    def test_direct_email_matches(self):
        msg = {
            "from_address": "alerts@hdfcbank.net",
            "subject": "Credit Card Statement - Nov 2026",
            "body": "Please find attached.",
            "attachments": [{"filename": "statement_nov.pdf"}],
        }
        rule = _match_rule(self.rules, msg)
        self.assertIsNotNone(rule)
        self.assertEqual(rule["name"], "HDFC-CC")

    def test_gmail_forwarded_email_matches(self):
        body = (
            "---------- Forwarded message ---------\n"
            "From: HDFC Bank <alerts@hdfcbank.net>\n"
            "Date: Sun, Dec 1, 2026 at 10:00 AM\n"
            "Subject: Credit Card Statement - Nov 2026\n"
        )
        msg = {
            "from_address": "mdfaisalpapa@gmail.com",
            "subject": "Fwd: Credit Card Statement - Nov 2026",
            "body": body,
            "attachments": [{"filename": "hdfc_cc.PDF"}],
        }
        rule = _match_rule(self.rules, msg)
        self.assertIsNotNone(rule)
        self.assertEqual(rule["name"], "HDFC-CC")

    def test_html_forwarded_email_matches(self):
        body = "<div><b>From:</b> ICICI Bank &lt;statements@icicibank.com&gt;<br>Subject: Monthly Account Statement</div>"
        msg = {
            "from_address": "mdfaisalpapa@gmail.com",
            "subject": "FW: Monthly Account Statement",
            "body": body,
            "attachments": [{"filename": "icici.xlsx"}],
        }
        self.assertEqual(_extract_forwarded_senders(body), ["statements@icicibank.com"])
        self.assertEqual(_normalize_subject("Fwd: Re: Monthly Account Statement"), "Monthly Account Statement")
        rule = _match_rule(self.rules, msg)
        self.assertIsNotNone(rule)
        self.assertEqual(rule["name"], "ICICI-SB")
