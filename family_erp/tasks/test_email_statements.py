import unittest
from unittest.mock import MagicMock, patch
from family_erp.tasks.email_statements import (
    _extract_forwarded_senders,
    _extract_pdf_rows,
    _match_rule,
    _normalize_subject,
    _pick_matching_attachment,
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

    def test_finding_10_pick_matching_attachment_prefers_statement_ext(self):
        attachments = [
            {"filename": "bank_logo.png"},
            {"filename": "statement_dec.pdf"},
        ]
        picked = _pick_matching_attachment(attachments, {"filename_pattern": ""})
        self.assertEqual(picked["filename"], "statement_dec.pdf")

    def test_pdf_decrypt_failure_raises_value_error(self):
        mock_reader = MagicMock()
        mock_reader.is_encrypted = True
        mock_reader.decrypt.return_value = 0
        with patch("pypdf.PdfReader", return_value=mock_reader):
            with self.assertRaises(ValueError):
                _extract_pdf_rows(b"%PDF-1.4", {"pdf_password": "wrong"})

    def test_invalid_regex_in_subject_pattern_falls_back(self):
        rules = [
            {
                "name": "BAD-REGEX",
                "from_pattern": "*hdfcbank.net",
                "subject_pattern": "[unclosed_bracket",
                "filename_pattern": "*.pdf",
            }
        ]
        msg = {
            "from_address": "alerts@hdfcbank.net",
            "subject": "Statement [unclosed_bracket Nov 2026",
            "body": "",
            "attachments": [{"filename": "stmt.pdf"}],
        }
        rule = _match_rule(rules, msg)
        self.assertIsNotNone(rule)
        self.assertEqual(rule["name"], "BAD-REGEX")

    def test_poll_continues_after_per_message_error(self):
        from unittest.mock import MagicMock, patch
        from family_erp.tasks.email_statements import poll_and_import_statements

        msgs = [
            {
                "message_id": "msg-fail-1",
                "from_address": "alerts@hdfcbank.net",
                "subject": "Credit Card Statement",
                "body": "",
                "attachments": [{"filename": "a.pdf", "content": b"bad"}],
            },
            {
                "message_id": "msg-ok-2",
                "from_address": "alerts@hdfcbank.net",
                "subject": "Credit Card Statement",
                "body": "",
                "attachments": [{"filename": "b.pdf", "content": b"good"}],
            },
        ]
        fake_doc = MagicMock()
        fake_doc.name = "LOG-002"
        fake_doc.attachment_file = "/private/files/b.pdf"

        def fake_save_att(fname, content):
            if fname == "a.pdf":
                raise RuntimeError("disk full")
            f = MagicMock()
            f.file_url = "/private/files/b.pdf"
            return f

        mock_db = MagicMock()
        mock_db.exists.return_value = False
        with patch("family_erp.tasks.email_statements.frappe.get_all", return_value=[
            {"name": "HDFC-CC", "company": "Test Co", "target_account": "HDFC", "from_pattern": "*hdfcbank.net", "subject_pattern": "Credit Card", "filename_pattern": "*.pdf"}
        ]), \
             patch("family_erp.tasks.email_statements._resolve_company_inboxes", return_value=[("Test Co", "Inbox 1")]), \
             patch("family_erp.tasks.email_statements._fetch_unread_statement_messages", return_value=msgs), \
             patch("family_erp.tasks.email_statements.frappe.db", mock_db), \
             patch("family_erp.tasks.email_statements._save_private_attachment", side_effect=fake_save_att), \
             patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=fake_doc), \
             patch("family_erp.tasks.email_statements.parse_statement_log") as mock_parse, \
             patch("family_erp.tasks.email_statements.frappe.log_error") as mock_log:
            processed = poll_and_import_statements()

        self.assertEqual(processed, 1)
        mock_db.rollback.assert_called_once()
        mock_log.assert_called_once()
        mock_parse.assert_called_once_with("LOG-002")

    def test_import_staged_rows_isolates_row_errors(self):
        from unittest.mock import MagicMock, patch
        from family_erp.tasks.email_statements import import_staged_rows

        row1 = MagicMock(stage_status="Pending", notes="", imported_reference="")
        row2 = MagicMock(stage_status="Pending", notes="", imported_reference="")
        log_doc = MagicMock()
        log_doc.staged_rows = [row1, row2]
        log_doc.rows_skipped = 0

        def fake_create(doc, row):
            if row is row1:
                return ("Journal Entry", "ACC-JV-001")
            raise ValueError("bad account")

        mock_db = MagicMock()
        with patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=log_doc), \
             patch("family_erp.tasks.email_statements._create_ledger_entry_for_row", side_effect=fake_create), \
             patch("family_erp.tasks.email_statements.frappe.db", mock_db), \
             patch("family_erp.tasks.email_statements.frappe.log_error") as mock_log:
            res = import_staged_rows("LOG-001")

        self.assertEqual(res["imported"], 1)
        self.assertEqual(res["errors"], 1)
        self.assertEqual(row1.stage_status, "Imported")
        self.assertEqual(row2.stage_status, "Error")
        self.assertIn("bad account", row2.notes)
        self.assertEqual(log_doc.status, "Partial")
        mock_db.rollback.assert_called_once()
        mock_log.assert_called_once()
