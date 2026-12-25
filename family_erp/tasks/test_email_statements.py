import unittest
from unittest.mock import MagicMock, patch
import frappe
from family_erp.api.portal import _validate_imap_hostname
from family_erp.tasks.email_statements import (
    _extract_forwarded_date,
    _extract_forwarded_senders,
    _extract_pdf_rows,
    _match_rule,
    _normalize_subject,
    _pick_matching_attachment,
    poll_and_import_statements,
    retry_error_rows,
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

    def test_extract_forwarded_date_formats(self):
        cases = [
            ("Date: Mon, 15 Jun 2026 at 10:23", "2026-06-15 10:23:00"),
            ("Date: Wed, 16 Sept 2026 at 11:54", "2026-09-16 11:54:00"),
            ("Date: Mon, Jun 15, 2026 at 10:23\u202fAM", "2026-06-15 10:23:00"),
            ("Date: Tue, Oct 15, 2026, 9:12 AM", "2026-10-15 09:12:00"),
            ("Date: Mon, 15 Jun 2026 10:23:45 +0530", "2026-06-15 10:23:45"),
            ("Sent: Monday, June 15, 2026 10:23 AM", "2026-06-15 10:23:00"),
            ("<div><b>Date:</b> Sat, 8 Aug 2026 at 18:36<br></div>", "2026-08-08 18:36:00"),
            ("No date header here", None),
            ("", None),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(_extract_forwarded_date(body), expected)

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

    def test_pdf_encrypted_no_password_raises_value_error(self):
        mock_reader = MagicMock()
        mock_reader.is_encrypted = True
        with patch("pypdf.PdfReader", return_value=mock_reader):
            with self.assertRaises(ValueError) as ctx:
                _extract_pdf_rows(b"%PDF-1.4", {})
            self.assertIn("password protected", str(ctx.exception).lower())

    def test_match_rule_exact_domain_blocks_spoofed_suffix(self):
        rules = [{"name": "HDFC", "from_pattern": "hdfcbank.net", "subject_pattern": "", "filename_pattern": ""}]
        self.assertIsNotNone(_match_rule(rules, {"from_address": "alerts@hdfcbank.net", "subject": "Stmt"}))
        self.assertIsNotNone(_match_rule(rules, {"from_address": "alerts@mail.hdfcbank.net", "subject": "Stmt"}))
        self.assertIsNone(_match_rule(rules, {"from_address": "alerts@hdfcbank.net.evil.com", "subject": "Stmt"}))

    def test_untrusted_outer_sender_logged_as_unmatched(self):
        inserted = []
        mock_doc = MagicMock()
        mock_doc.name = "LOG-1"
        mock_doc.attachment_file = None
        mock_doc.insert.side_effect = lambda **kw: inserted.append(kw)

        def fake_get_doc(arg):
            inserted.append(arg)
            return mock_doc

        msg = {"message_id": "m1", "from_address": "Evil <evil@attacker.com>", "subject": "Credit Card Statement"}
        with (
            patch("family_erp.tasks.email_statements.frappe.get_all", side_effect=[
                [{"name": "R1", "company": "FH", "target_account": "Card", "from_pattern": "*"}],
                ["trusted@example.com"],
            ]),
            patch("family_erp.tasks.email_statements._resolve_company_inboxes", return_value=[("FH", "Inbox-FH")]),
            patch("family_erp.tasks.email_statements._fetch_unread_statement_messages", return_value=[msg]),
            patch("family_erp.tasks.email_statements.frappe.db", MagicMock(exists=MagicMock(return_value=False))),
            patch("family_erp.tasks.email_statements.frappe.get_doc", side_effect=fake_get_doc),
            patch("family_erp.tasks.email_statements.parse_statement_log") as mock_parse,
        ):
            count = poll_and_import_statements(company="FH")
            self.assertEqual(count, 1)
            self.assertEqual(inserted[0]["status"], "Unmatched")
            self.assertEqual(inserted[0]["error_log"], "Sender not trusted")
            self.assertNotIn("error_message", inserted[0])
            mock_parse.assert_not_called()

    def test_empty_forwarder_list_keeps_permissive_matching(self):
        mock_doc = MagicMock(name="LOG-2", attachment_file=None)
        msg = {"message_id": "m2", "from_address": "alerts@hdfcbank.net", "subject": "Credit Card Statement"}
        with (
            patch("family_erp.tasks.email_statements.frappe.get_all", side_effect=[
                [{"name": "R1", "company": "FH", "target_account": "Card", "from_pattern": "hdfcbank.net", "subject_pattern": "Statement"}],
                [],
            ]),
            patch("family_erp.tasks.email_statements._resolve_company_inboxes", return_value=[("FH", "Inbox-FH")]),
            patch("family_erp.tasks.email_statements._fetch_unread_statement_messages", return_value=[msg]),
            patch("family_erp.tasks.email_statements.frappe.db", MagicMock(exists=MagicMock(return_value=False))),
            patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=mock_doc) as mock_get_doc,
            patch("family_erp.tasks.email_statements.frappe.log_error") as mock_log_err,
        ):
            count = poll_and_import_statements(company="FH")
            self.assertEqual(count, 1)
            mock_log_err.assert_called_once()
            self.assertEqual(mock_get_doc.call_args[0][0]["status"], "Fetched")

    def test_validate_imap_hostname_rejects_localhost_and_private_ips(self):
        self.assertEqual(_validate_imap_hostname("imap.gmail.com"), "imap.gmail.com")
        for bad in ("localhost", "127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254", "bad host"):
            with (
                patch("family_erp.api.portal._", side_effect=lambda s: s),
                patch.object(frappe, "throw", side_effect=lambda msg, exc=Exception: (_ for _ in ()).throw(exc(msg))),
            ):
                with self.assertRaises(Exception):
                    _validate_imap_hostname(bad)

    def test_retry_error_rows_with_identical_imported_twin(self):
        row1 = MagicMock(
            stage_status="Imported",
            row_hash="same-hash",
            target_account="Bank - FH",
            tx_date="2026-12-01",
            tx_type="Expense",
            orig_tx_type="Expense",
            reference_no="",
            amount=500.0,
            notes="",
        )
        row2 = MagicMock(
            stage_status="Error",
            row_hash="same-hash",
            target_account="Bank - FH",
            tx_date="2026-12-01",
            tx_type="Expense",
            orig_tx_type="Expense",
            reference_no="",
            amount=500.0,
            notes="Previous error",
        )
        log_doc = MagicMock(
            name="LOG-TWIN",
            company="FH",
            statement_rule="R1",
            staged_rows=[row1, row2],
        )
        mock_db = MagicMock()
        mock_db.sql.return_value = []
        with (
            patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=log_doc),
            patch("family_erp.tasks.email_statements.frappe.get_all", return_value=[]),
            patch("family_erp.tasks.email_statements.frappe.db", mock_db),
            patch("family_erp.tasks.email_statements._duplicate_reason", return_value=""),
            patch("family_erp.tasks.email_statements._create_ledger_entry_for_row", return_value=("Journal Entry", "ACC-JV-0099")) as mock_create,
        ):
            res = retry_error_rows("LOG-TWIN")
            self.assertEqual(res["imported"], 1)
            self.assertEqual(row2.stage_status, "Imported")
            mock_create.assert_called_once()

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
        self.assertTrue(any("Statement poll failed" in str(c) for c in mock_log.call_args_list))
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
        self.assertEqual(res["error_messages"], ["bad account"])
        self.assertEqual(row1.stage_status, "Imported")
        self.assertEqual(row2.stage_status, "Error")
        self.assertIn("bad account", row2.notes)
        self.assertEqual(log_doc.status, "Partial")
        mock_db.rollback.assert_called_once()
        mock_log.assert_called_once()

    def test_import_staged_rows_retries_error_rows_and_strips_html(self):
        from unittest.mock import MagicMock, patch
        from family_erp.tasks.email_statements import import_staged_rows

        row1 = MagicMock(stage_status="Error", notes="old error", imported_reference="")
        row2 = MagicMock(stage_status="Pending", notes="", imported_reference="")
        log_doc = MagicMock()
        log_doc.staged_rows = [row1, row2]
        log_doc.rows_skipped = 0

        def fake_create(doc, row):
            if row is row1:
                return ("Journal Entry", "ACC-JV-002")
            raise ValueError("Period closed</br >Contact admin")

        mock_db = MagicMock()
        with patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=log_doc), \
             patch("family_erp.tasks.email_statements._create_ledger_entry_for_row", side_effect=fake_create), \
             patch("family_erp.tasks.email_statements.frappe.db", mock_db), \
             patch("family_erp.tasks.email_statements.frappe.log_error"):
            res = import_staged_rows("LOG-002")

        self.assertEqual(res["imported"], 1)
        self.assertEqual(res["errors"], 1)
        self.assertEqual(res["error_messages"], ["Period closed Contact admin"])
        self.assertEqual(row1.stage_status, "Imported")
        self.assertEqual(row1.notes, "")
        self.assertEqual(row2.stage_status, "Error")
        self.assertEqual(log_doc.status, "Partial")
