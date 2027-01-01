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
            "from_address": "user@example.com",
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
            "from_address": "user@example.com",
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
            patch("family_erp.tasks.email_statements.frappe.get_all", return_value=[
                {"name": "R1", "company": "FH", "target_account": "Card", "from_pattern": "*"},
            ]),
            patch("family_erp.tasks.email_statements._get_company_forwarders", return_value=["trusted@example.com"]),
            patch("family_erp.tasks.email_statements._resolve_inbound_group_for_message", return_value=None),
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
        mock_doc = MagicMock(attachment_file=None)
        mock_doc.name = "LOG-2"
        msg = {"message_id": "m2", "from_address": "alerts@hdfcbank.net", "subject": "Credit Card Statement"}
        with (
            patch("family_erp.tasks.email_statements.frappe.get_all", return_value=[
                {"name": "R1", "company": "FH", "target_account": "Card", "from_pattern": "hdfcbank.net", "subject_pattern": "Statement"},
            ]),
            patch("family_erp.tasks.email_statements._get_company_forwarders", return_value=[]),
            patch("family_erp.tasks.email_statements._resolve_inbound_group_for_message", return_value=None),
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
            narration="ATM Withdrawal",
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
            narration="ATM Withdrawal",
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

    def test_axis_cc_detection_and_parsing(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _extract_axis_cc_rows, _is_axis_cc_statement

        page_text = "\n".join([
            "Airtel Axis Bank Rupay Credit Card",
            "MOHAMMED FAISAL",
            "Account Summary",
            "DATE TRANSACTION DETAILS MERCHANT CATEGORY AMOUNT (Rs.)",
            "Card No: 653036******6866 Name MOHAMMED FAISAL",
            "29/10/2026 BBPS PAYMENT RECEIVED - HD016301BAMAAAEOJBC7 649.00 Cr",
            "29/10/2026 UPI/P K TRADERS/Q176000360@YBL/FAISALPAPA-13@OK DEPT STORES 200.00 Dr",
            "07/11/2026 CASHBACK CREDIT OCT26-BASE 1%:7 7.00 Cr",
            "Card No: 451457******0169 Name MOHAMMED FAISAL",
            "01/07/2026 PAYMENT TRANSFERRED TO 6866 23.65 Dr",
            "**** End of Statement ****",
            "axis.bank.in/support",
        ])
        self.assertTrue(_is_axis_cc_statement([page_text]))

        rule = SimpleNamespace(date_format="DD/MM/YYYY", debit_tx_type="Expense", credit_tx_type="Income", section_filter="Auto")
        mappings = {
            "6866": {"target_account": "Credit Card - Axis Airtel - FH", "default_counter_account": "", "skip": False},
            "0169": {"target_account": "Credit Card - Axis MyZone - FH", "default_counter_account": "", "skip": False},
        }
        meta = {}
        rows = _extract_axis_cc_rows([page_text], rule, mappings, meta=meta)
        self.assertEqual(len(rows), 4)
        self.assertEqual(meta["detected_suffixes"], ["6866", "0169"])

        self.assertEqual(rows[0]["tx_date"], "2026-10-29")
        self.assertEqual(rows[0]["tx_type"], "Income")
        self.assertEqual(rows[0]["amount"], 649.0)
        self.assertEqual(rows[0]["reference_no"], "HD016301BAMAAAEOJBC7")
        self.assertEqual(rows[0]["target_account"], "Credit Card - Axis Airtel - FH")

        self.assertEqual(rows[1]["tx_date"], "2026-10-29")
        self.assertEqual(rows[1]["tx_type"], "Expense")
        self.assertEqual(rows[1]["amount"], 200.0)
        self.assertEqual(rows[1]["target_account"], "Credit Card - Axis Airtel - FH")

        self.assertEqual(rows[2]["tx_type"], "Income")
        self.assertEqual(rows[2]["amount"], 7.0)

        self.assertEqual(rows[3]["tx_date"], "2026-07-01")
        self.assertEqual(rows[3]["tx_type"], "Expense")
        self.assertEqual(rows[3]["amount"], 23.65)
        self.assertEqual(rows[3]["target_account"], "Credit Card - Axis MyZone - FH")

    def test_sc_cc_detection_and_parsing(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _extract_sc_cc_rows, _is_sc_cc_statement

        page1 = "\n".join([
            "Credit Card Statement",
            "TEST USER Credit Card Account Number : 1010000000000001",
            "Super Value Titanium Mastercard 554623XXXXXX4116",
            "Date Description Transaction Reference Rewards Type Amount (INR)",
            "040326 CUR3XEK1DRKZW9 - Bill Desk 0 001 1010.00 CR",
            "Payment",
            "Super Value Titanium Mastercard 554623XXXXXX7224",
            "Date Description Transaction Reference Rewards Type Amount (INR)",
            "070326 THE ELITE PETROL SERV, 70000000000000000000001 51 001 1010.00",
            "CHENNAI",
            "REWARDS POINTS SUMMARY",
        ])
        page2 = "Credit Cards GSTN: 27AABCS4681D2ZD"
        self.assertTrue(_is_sc_cc_statement([page1, page2]))

        rule = SimpleNamespace(date_format="auto", debit_tx_type="Expense", credit_tx_type="Income", section_filter="Auto")
        meta = {}
        rows = _extract_sc_cc_rows([page1, page2], rule, {}, meta=meta)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["tx_date"], "2026-03-04")
        self.assertEqual(rows[0]["tx_type"], "Income")
        self.assertEqual(rows[0]["amount"], 1010.0)
        self.assertEqual(rows[0]["reference_no"], "CUR3XEK1DRKZW9")
        self.assertIn("Bill Desk Payment", rows[0]["narration"])

        self.assertEqual(rows[1]["tx_date"], "2026-03-07")
        self.assertEqual(rows[1]["tx_type"], "Expense")
        self.assertEqual(rows[1]["amount"], 1010.0)
        self.assertEqual(rows[1]["reference_no"], "70000000000000000000001")
        self.assertIn("CHENNAI", rows[1]["narration"])

    def test_dbs_cc_detection_and_parsing(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _extract_dbs_cc_rows, _is_dbs_cc_statement

        page1 = "\n".join([
            "CREDIT CARD STATEMENT",
            "Hello! We hope your DBS Spark Credit Card has been making way for more joy",
            "Card No: 451487******3443",
            "DOMESTIC TRANSACTIONS",
            "Date Transaction ID Transaction Description Amount in INR Cash Points",
            "18-02-2026 70000000000000000000002 RAZ*TEST MERCHANT, HTTPS://EXAMPLE, IN 1.00 Dr",
            "06-03-2026 HD000000000000000001 Digital Payment - HD000000000000000001 116.82 Cr",
            "Download Now",
        ])
        self.assertTrue(_is_dbs_cc_statement([page1]))
        rule = SimpleNamespace(date_format="auto", debit_tx_type="Expense", credit_tx_type="Income", section_filter="Auto")
        rows = _extract_dbs_cc_rows([page1], rule, {})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["tx_date"], "2026-02-18")
        self.assertEqual(rows[0]["tx_type"], "Expense")
        self.assertEqual(rows[0]["amount"], 1.0)
        self.assertEqual(rows[0]["reference_no"], "70000000000000000000002")
        self.assertEqual(rows[1]["tx_date"], "2026-03-06")
        self.assertEqual(rows[1]["tx_type"], "Income")
        self.assertEqual(rows[1]["amount"], 116.82)
        self.assertEqual(rows[1]["reference_no"], "HD000000000000000001")

    def test_axis_cc_alphanumeric_ref_no_crash(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _extract_axis_cc_rows

        page_text = "\n".join([
            "AXIS BANK",
            "ACCOUNT SUMMARY",
            "Card No: 451457******0001 Name TEST USER",
            "TRANSACTION DETAILS",
            "DATE TRANSACTION DETAILS MERCHANT CATEGORY AMOUNT (Rs.)",
            "12/11/2026 AMAZON PAY TXN70000000000000001 SHOPPING 499.00 Dr",
            "**** End of Statement ****",
        ])
        rule = SimpleNamespace(date_format="DD/MM/YYYY", debit_tx_type="Expense", credit_tx_type="Income", section_filter="Auto")
        rows = _extract_axis_cc_rows([page_text], rule, {})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reference_no"], "TXN70000000000000001")

    def test_hdfc_cc_with_account_mapping_override(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _extract_hdfc_cc_rows

        page_text = "\n".join([
            "HDFC BANK CREDIT CARDS",
            "Card No: 437546XXXXXX1234",
            "05/12/2026| 10:30 SWIGGY BANGALORE C 450.00 l",
        ])
        rule = SimpleNamespace(date_format="DD/MM/YYYY", debit_tx_type="Expense", credit_tx_type="Income", section_filter="Auto")
        mappings = {"1234": {"target_account": "Credit Card - HDFC - FH", "default_counter_account": "", "skip": False}}
        rows = _extract_hdfc_cc_rows([page_text], rule, mappings)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["target_account"], "Credit Card - HDFC - FH")

    def test_dbs_cc_international_transactions(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _extract_dbs_cc_rows

        page1 = "\n".join([
            "DBS SPARK",
            "Card No: 451487******3443",
            "INTERNATIONAL TRANSACTIONS",
            "Date Transaction ID Transaction Description Amount in INR Cash Points",
            "20-02-2026 70000000000000000000003 OPENAI, SAN FRANCISCO, US 1750.00 Dr",
            "Download Now",
        ])
        rule = SimpleNamespace(date_format="auto", debit_tx_type="Expense", credit_tx_type="Income", section_filter="Auto")
        rows = _extract_dbs_cc_rows([page1], rule, {})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["amount"], 1750.0)
        self.assertEqual(rows[0]["tx_date"], "2026-02-20")

    def test_tx_alert_date_skips_invalid_match(self):
        from family_erp.tasks.parsers.tx_alerts import _parse_alert_date
        self.assertEqual(_parse_alert_date("Order 99/99/2026 debited on 19/12/2026", fallback="2026-01-01"), "2026-12-19")

    def test_has_possible_je_match_scopes_account_and_remark_refs(self):
        from family_erp.tasks.email_statements import _has_possible_je_match

        fake_db = MagicMock()
        # Different ref embedded in user_remark -> NOT a duplicate
        fake_db.sql.return_value = [frappe._dict({
            "name": "ACC-JV-1",
            "cheque_no": "",
            "user_remark": "Cheque No.:633827772300 UPI/DR/633840018954/VINDHYA C",
        })]
        with patch("family_erp.tasks.email_statements.frappe.db", fake_db):
            self.assertFalse(
                _has_possible_je_match("Faisal Household", "2026-12-03", 50.0, "133674713489", target_account="Credit Card - HDFC TATA Neu - FH")
            )
            sql_called, params_called = fake_db.sql.call_args[0]
            self.assertIn("tabJournal Entry Account", sql_called)
            self.assertIn("Credit Card - HDFC TATA Neu - FH", params_called)

        # Matching ref embedded in user_remark -> IS a duplicate
        with patch("family_erp.tasks.email_statements.frappe.db", fake_db):
            self.assertTrue(
                _has_possible_je_match("Faisal Household", "2026-12-03", 50.0, "633840018954", target_account="Credit Card - HDFC TATA Neu - FH")
            )

    def test_hdfc_debit_card_reversal_alert_narration(self):
        from family_erp.tasks.parsers.tx_alerts import parse_tx_alert_email
        body = (
            "Dear Card Member, We note that a transaction for Rs 38000.00, on your "
            "HDFC Bank Debit Card ending 7029 at CCBBPSNO on 28-12-2026 21:01:41 is reversed. "
            "Contact Bank if refund is not received in 7 days."
        )
        res = parse_tx_alert_email(
            subject="View: Account update for your HDFC Bank A/c",
            body=body,
            from_address="alerts@hdfcbank.bank.in",
            received_on="2026-12-28 21:01:48",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res["tx_type"], "Income")
        self.assertEqual(res["amount"], 38000.0)
        self.assertEqual(res["account_suffix"], "7029")
        self.assertEqual(res["merchant"], "CCBBPSNO")
        self.assertEqual(res["narration"], "Reversal at CCBBPSNO (XX7029)")

    def test_cleanup_old_statement_pdfs_dry_run_and_execute(self):
        from family_erp.tasks.email_statements import cleanup_old_statement_pdfs

        fake_log = frappe._dict({
            "name": "STMT-LOG-OLD-1",
            "message_id": "abc@bank.com",
            "company": "Test Co",
            "status": "Imported",
            "attachment_file": "/private/files/old_stmt.pdf",
        })
        fake_file = frappe._dict({
            "name": "FILE-1",
            "file_name": "old_stmt.pdf",
            "file_url": "/private/files/old_stmt.pdf",
            "file_size": 12345,
            "attached_to_doctype": "Email Statement Log",
        })

        import datetime
        fixed_now = datetime.datetime(2026, 12, 30, 5, 0, 0)
        fake_db = MagicMock()
        fake_db.sql.return_value = [fake_log]
        fake_db.get_value.return_value = "COMM-1"

        with patch("frappe.utils.now_datetime", return_value=fixed_now), \
             patch("family_erp.tasks.email_statements.frappe.db", fake_db), \
             patch("family_erp.tasks.email_statements.frappe.get_all", side_effect=[[fake_file], [], []]), \
             patch("family_erp.tasks.email_statements.frappe.delete_doc") as mock_del:
            res = cleanup_old_statement_pdfs(days=60, dry_run=1)
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["logs_matched"], 1)
            self.assertEqual(res["files_deleted"], 1)
            self.assertEqual(res["bytes_freed"], 12345)
            mock_del.assert_not_called()
            fake_db.set_value.assert_not_called()
            fake_db.commit.assert_not_called()

        with patch("frappe.utils.now_datetime", return_value=fixed_now), \
             patch("family_erp.tasks.email_statements.frappe.db", fake_db), \
             patch("family_erp.tasks.email_statements.frappe.get_all", side_effect=[[fake_file], [], []]), \
             patch("family_erp.tasks.email_statements.frappe.delete_doc") as mock_del:
            res = cleanup_old_statement_pdfs(days=60, dry_run=0)
            self.assertFalse(res["dry_run"])
            self.assertEqual(res["files_deleted"], 1)
            mock_del.assert_called_once_with("File", "FILE-1", ignore_permissions=True)
            fake_db.set_value.assert_called_once_with("Email Statement Log", "STMT-LOG-OLD-1", "attachment_file", "", update_modified=False)
            fake_db.commit.assert_called_once()

    def test_refetch_statement_pdf_from_email_by_hash(self):
        import hashlib
        from email.message import EmailMessage
        from family_erp.tasks.email_statements import refetch_statement_pdf_from_email

        pdf1 = b"%PDF-1.4 dummy-one"
        pdf2 = b"%PDF-1.4 dummy-two-match"
        pdf2_hash = hashlib.sha256(pdf2).hexdigest()

        em = EmailMessage()
        em["From"] = "statements@bank.com"
        em["To"] = "family.erp@gmail.com"
        em["Subject"] = "Monthly Statement"
        em["Message-ID"] = "<stmt-99@bank.com>"
        em.set_content("Attached")
        em.add_attachment(pdf1, maintype="application", subtype="pdf", filename="first.pdf")
        em.add_attachment(pdf2, maintype="application", subtype="pdf", filename="second.pdf")
        raw_bytes = em.as_bytes()

        fake_log = frappe._dict({
            "name": "STMT-LOG-OLD-2",
            "message_id": "stmt-99@bank.com",
            "company": "Test Co",
            "attachment_file": "",
            "file_hash": pdf2_hash,
            "statement_rule": None,
        })
        fake_acc = MagicMock(
            name="Statement Inbox - Test Co",
            email_server="imap.gmail.com",
            email_id="family.erp@gmail.com",
            incoming_port="993",
            use_ssl=1,
        )
        fake_acc.get_password.return_value = "secret"

        fake_imap = MagicMock()
        fake_imap.search.return_value = ("OK", [b"42"])
        fake_imap.fetch.return_value = ("OK", [(b"42 (BODY[] {100})", raw_bytes)])

        fake_fdoc = frappe._dict({"file_name": "second.pdf", "file_url": "/private/files/second.pdf"})
        inserted_doc = MagicMock()
        inserted_doc.insert.return_value = fake_fdoc

        fake_db = MagicMock()
        fake_db.exists.return_value = True

        with patch("family_erp.tasks.email_statements.frappe.db", fake_db), \
             patch("family_erp.tasks.email_statements.frappe.get_doc", side_effect=[fake_log, inserted_doc]), \
             patch("family_erp.tasks.email_statements._resolve_email_account_for_log", return_value=fake_acc), \
             patch("imaplib.IMAP4_SSL", return_value=fake_imap):
            res = refetch_statement_pdf_from_email("STMT-LOG-OLD-2")
            self.assertTrue(res["ok"])
            self.assertFalse(res["already_present"])
            self.assertEqual(res["file_name"], "second.pdf")
            self.assertEqual(res["file_url"], "/private/files/second.pdf")
            self.assertEqual(res["file_size"], len(pdf2))
            fake_imap.select.assert_called_once_with("INBOX", readonly=True)
            fake_imap.fetch.assert_called_once_with(b"42", "(BODY.PEEK[])")
            fake_imap.logout.assert_called_once()
            fake_db.set_value.assert_called_once_with("Email Statement Log", "STMT-LOG-OLD-2", {"attachment_file": "/private/files/second.pdf"}, update_modified=False)
            fake_db.commit.assert_called_once()

    def test_build_forwarder_company_map_flags_conflicts(self):
        from types import SimpleNamespace
        from family_erp.tasks.email_statements import _build_forwarder_company_map

        mock_db = MagicMock()
        mock_db.table_exists.return_value = True
        mock_db.sql.return_value = [
            {"company": "Co A", "email": "Alice@Example.com"},
            {"company": "Co A", "email": "shared@example.com"},
            {"company": "Co B", "email": "bob@example.com"},
            {"company": "Co B", "email": "shared@example.com"},
        ]
        with (
            patch("family_erp.tasks.email_statements.frappe.db", mock_db),
            patch("family_erp.tasks.email_statements.frappe.get_single", return_value=SimpleNamespace(statement_forwarders=[])),
            patch("family_erp.tasks.email_statements.frappe.log_error") as mock_log,
        ):
            fmap = _build_forwarder_company_map()
            self.assertEqual(fmap["alice@example.com"], "Co A")
            self.assertEqual(fmap["bob@example.com"], "Co B")
            self.assertIsNone(fmap["shared@example.com"])
            mock_log.assert_called_once()

    def test_shared_inbox_routes_by_1_to_1_forwarder_and_fails_closed(self):
        inserted = []
        mock_doc = MagicMock(attachment_file=None)
        mock_doc.name = "LOG-SHARED"

        def fake_get_doc(arg):
            inserted.append(arg)
            return mock_doc

        msg_bob = {
            "message_id": "shared-m1",
            "from_address": "Bob <bob@example.com>",
            "subject": "Credit Card Statement",
        }
        msg_unknown = {
            "message_id": "shared-m2",
            "from_address": "Stranger <stranger@example.com>",
            "subject": "Credit Card Statement",
        }
        with (
            patch("family_erp.tasks.email_statements.frappe.get_all", return_value=[
                {"name": "R-B", "company": "Co B", "target_account": "Card - B", "from_pattern": "example.com", "subject_pattern": "Statement"},
            ]),
            patch("family_erp.tasks.email_statements._build_forwarder_company_map", return_value={"bob@example.com": "Co B"}),
            patch("family_erp.tasks.email_statements._is_shared_email_account", return_value=True),
            patch("family_erp.tasks.email_statements._get_company_forwarders", return_value=[]),
            patch("family_erp.tasks.email_statements._resolve_inbound_group_for_message", return_value=None),
            patch("family_erp.tasks.email_statements._resolve_company_inboxes", return_value=[("Co A", "Shared Inbox")]),
            patch("family_erp.tasks.email_statements._fetch_unread_statement_messages", return_value=[msg_bob, msg_unknown]),
            patch("family_erp.tasks.email_statements.frappe.db", MagicMock(exists=MagicMock(return_value=False))),
            patch("family_erp.tasks.email_statements.frappe.get_doc", side_effect=fake_get_doc),
            patch("family_erp.tasks.email_statements.parse_statement_log"),
        ):
            count = poll_and_import_statements()
            self.assertEqual(count, 2)
            # Bob's mail routes to Co B and matches R-B even though Shared Inbox belongs to Co A (and Co A has no rules)
            self.assertEqual(inserted[0]["company"], "Co B")
            self.assertEqual(inserted[0]["statement_rule"], "R-B")
            self.assertEqual(inserted[0]["status"], "Fetched")
            # Unknown sender on shared inbox fails closed
            self.assertEqual(inserted[1]["status"], "Unmatched")
            self.assertEqual(inserted[1]["error_log"], "Sender not trusted")

    def test_shared_inbox_alerts_route_by_1_to_1_forwarder(self):
        from family_erp.tasks.email_statements import poll_and_import_alerts

        msg_bob = {
            "message_id": "alert-shared-1",
            "from_address": "Bob <bob@example.com>",
            "subject": "UPI alert",
            "attachments": [],
        }
        with (
            patch("family_erp.tasks.email_statements._resolve_company_inboxes", return_value=[("Co A", "Shared Inbox")]),
            patch("family_erp.tasks.email_statements.frappe.get_all", return_value=[]),
            patch("family_erp.tasks.email_statements._build_forwarder_company_map", return_value={"bob@example.com": "Co B"}),
            patch("family_erp.tasks.email_statements._is_shared_email_account", return_value=True),
            patch("family_erp.tasks.email_statements._get_company_forwarders", return_value=[]),
            patch("family_erp.tasks.email_statements._resolve_inbound_group_for_message", return_value=None),
            patch("family_erp.tasks.email_statements._fetch_unread_statement_messages", return_value=[msg_bob]),
            patch("family_erp.tasks.email_statements.frappe.db", MagicMock(exists=MagicMock(return_value=False), get_value=MagicMock(return_value=None))),
            patch("family_erp.tasks.email_statements._handle_sbi_unipay_message", return_value=False),
            patch("family_erp.tasks.email_statements._handle_alert_message", return_value=True) as mock_alert,
        ):
            count = poll_and_import_alerts()
            self.assertEqual(count, 1)
            self.assertEqual(mock_alert.call_args[0][1], "Co B")

    def test_verify_autoforward_header_via_imap_accepts_matching_x_forwarded_for(self):
        from family_erp.tasks.email_statements import _verify_autoforward_header_via_imap

        fake_acc = MagicMock(
            name="Shared Inbox",
            email_server="imap.gmail.com",
            email_id="family.erp@gmail.com",
            incoming_port="993",
            use_ssl=1,
        )
        fake_acc.get_password.return_value = "secret"

        fake_imap = MagicMock()
        fake_imap.search.return_value = ("OK", [b"17"])
        fake_imap.fetch.return_value = (
            "OK",
            [(b"17 (BODY[HEADER.FIELDS ...])", b"X-Forwarded-For: mdfaisalpapa@gmail.com family.erp@gmail.com\r\n\r\n")],
        )

        mock_db = MagicMock(exists=MagicMock(return_value=True))
        with (
            patch("family_erp.tasks.email_statements.frappe.db", mock_db),
            patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=fake_acc),
            patch("imaplib.IMAP4_SSL", return_value=fake_imap),
        ):
            verified = _verify_autoforward_header_via_imap(
                "Shared Inbox",
                "<msg1@alerts.sbi.bank.in>",
                ["mdfaisalpapa@gmail.com"],
            )
            self.assertEqual(verified, "mdfaisalpapa@gmail.com")
            fake_imap.select.assert_called_once_with("INBOX", readonly=True)
            fake_imap.logout.assert_called_once()

        # Spoofed/missing X-Forwarded-For must fail closed
        fake_imap.fetch.return_value = ("OK", [(b"17 (BODY[HEADER.FIELDS ...])", b"Subject: Fake\r\n\r\n")])
        with (
            patch("family_erp.tasks.email_statements.frappe.db", mock_db),
            patch("family_erp.tasks.email_statements.frappe.get_doc", return_value=fake_acc),
            patch("imaplib.IMAP4_SSL", return_value=fake_imap),
        ):
            self.assertIsNone(
                _verify_autoforward_header_via_imap(
                    "Shared Inbox",
                    "<msg2@alerts.sbi.bank.in>",
                    ["mdfaisalpapa@gmail.com"],
                )
            )

    def test_resolve_company_for_message_uses_verified_autoforward(self):
        from family_erp.tasks.email_statements import _resolve_company_for_message

        msg = {
            "message_id": "112606@bbps.sbi",
            "from_address": "donotreply.bbps@alerts.sbi.bank.in",
            "recipients": "mdfaisalpapa@gmail.com",
        }
        with (
            patch("family_erp.tasks.email_statements._resolve_inbound_group_for_message", return_value=None),
            patch("family_erp.tasks.email_statements._verify_autoforward_header_via_imap", return_value="mdfaisalpapa@gmail.com") as mock_verify,
        ):
            comp, trusted, skip = _resolve_company_for_message(
                msg=msg,
                outer_email="donotreply.bbps@alerts.sbi.bank.in",
                inbox_company="Co A",
                forwarder_map={"mdfaisalpapa@gmail.com": "Faisal Household"},
                inbox_forwarders=[],
                is_shared=True,
                email_account="Shared Inbox",
            )
            self.assertEqual(comp, "Faisal Household")
            self.assertTrue(trusted)
            self.assertFalse(skip)
            mock_verify.assert_called_once()

        # When IMAP verification fails, shared inbox fails closed
        with (
            patch("family_erp.tasks.email_statements._resolve_inbound_group_for_message", return_value=None),
            patch("family_erp.tasks.email_statements._verify_autoforward_header_via_imap", return_value=None),
        ):
            comp, trusted, skip = _resolve_company_for_message(
                msg=msg,
                outer_email="donotreply.bbps@alerts.sbi.bank.in",
                inbox_company="Co A",
                forwarder_map={"mdfaisalpapa@gmail.com": "Faisal Household"},
                inbox_forwarders=[],
                is_shared=True,
                email_account="Shared Inbox",
            )
            self.assertFalse(trusted)
            self.assertFalse(skip)

    def test_hdfc_billpay_parser_success_and_ignore(self):
        from family_erp.tasks.parsers.hdfc_billpay import is_hdfc_billpay_message, parse_hdfc_billpay_email

        body_ok = (
            "From: HDFC Bank Bill Pay <hdfcbankbillpay@billdesk.in>\n"
            "Your Kotak Mahindra Bank Credit Card bill payment has been processed successfully via SmartPay.\n"
            "registered on your HDFC Bank Debit Card ending 7029.\n"
            "Biller Name: Kotak Mahindra Bank Credit Card\n"
            "Registered Mobile Number:XXXXXX8019\n"
            "Last 4 digits of Credit Card Number:7839\n"
            "Bill Amount (Rs.): 15000.00\n"
            "Payment Date: 30-Dec-2026\n"
            "Transaction Reference No: HGANP123456789016532\n"
        )
        self.assertTrue(is_hdfc_billpay_message(subject="Fwd: Alert: Bill payment processed successfully on BillPay", body=body_ok))
        parsed = parse_hdfc_billpay_email(subject="Fwd: Alert: Bill payment processed successfully on BillPay", body=body_ok)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["tx_date"], "2026-12-30")
        self.assertEqual(parsed["amount"], 15000.0)
        self.assertEqual(parsed["source_last4"], "7029")
        self.assertEqual(parsed["dest_last4"], "7839")
        self.assertEqual(parsed["reference_no"], "HGANP123456789016532")
        self.assertEqual(parsed["tx_type"], "Transfer")

        # Declined / scheduled / new biller must return None
        body_decl = body_ok.replace("processed successfully", "declined")
        self.assertIsNone(parse_hdfc_billpay_email(subject="Alert: Bill payment declined on BillPay", body=body_decl))
        self.assertIsNone(parse_hdfc_billpay_email(subject="Bill Scheduled for automatic payment under Standing Instruction in BillPay", body=body_ok))
        self.assertIsNone(parse_hdfc_billpay_email(subject="Alert: New biller added successfully on BillPay", body=body_ok))
