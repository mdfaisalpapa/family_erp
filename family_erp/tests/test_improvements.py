# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""DB-independent unit tests for escaping, auth helpers, rule re-exports, and balance alerts."""

import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import frappe

from family_erp.api import portal, portal_common, portal_rules
from family_erp.tasks.parsers.tx_alerts import (
	parse_balance_alert_email,
	parse_balance_alert_emails,
)


class TestImprovements(unittest.TestCase):
	def test_parse_balance_alert_email_single(self):
		out = parse_balance_alert_email(
			subject="View: Account update for your HDFC Bank A/c",
			body="Dear Customer, Available balance in your account ending XX1234 is Rs. 1,25,430.50 as on 19-12-2026.",
			received_on="2026-12-19",
		)
		self.assertIsNotNone(out)
		self.assertEqual(out["account_suffix"], "1234")
		self.assertEqual(out["balance"], 125430.5)
		self.assertEqual(out["as_on"], "2026-12-19")
		self.assertEqual(out["source_kind"], "balance_alert")

	def test_parse_balance_alert_email_non_matching(self):
		self.assertIsNone(parse_balance_alert_email(subject="Hello", body="No balance here"))

	def test_parse_balance_alert_emails_bulk_hr_split_and_dedup(self):
		body = (
			"<p>Dear Customer, Available balance in your account ending XX1234 is INR 50,000.00 as on 18-12-2026.</p>"
			"<hr/>"
			"<p>Dear Customer, Available balance in your account ending XX5678 is Rs. 75,250.25 as on 19-12-2026.</p>"
			"<hr>"
			"<p>Dear Customer, Available balance in your account ending XX1234 is INR 50,000.00 as on 18-12-2026.</p>"
		)
		out = parse_balance_alert_emails(subject="Bulk Balance Alerts", body=body, received_on="2026-12-19")
		self.assertEqual(len(out), 2)
		self.assertEqual(out[0]["account_suffix"], "1234")
		self.assertEqual(out[0]["balance"], 50000.0)
		self.assertEqual(out[1]["account_suffix"], "5678")
		self.assertEqual(out[1]["balance"], 75250.25)

	def test_require_portal_write_allows_writer_and_blocks_readonly(self):
		def _fake_throw(msg, exc=frappe.ValidationError):
			raise exc(msg)

		with (
			mock.patch.object(portal_common, "_", side_effect=lambda s: s),
			mock.patch.object(portal_common.frappe, "throw", side_effect=_fake_throw),
		):
			with mock.patch.object(portal_common, "resolve_portal_company", return_value=("Test Co", True)):
				self.assertEqual(portal_common.require_portal_write(), "Test Co")

			with mock.patch.object(portal_common, "resolve_portal_company", return_value=("Test Co", False)):
				with self.assertRaises(frappe.PermissionError):
					portal_common.require_portal_write()

	def test_require_system_manager_enforces_role_and_auth(self):
		from types import SimpleNamespace

		def _fake_throw(msg, exc=frappe.ValidationError):
			raise exc(msg)

		with (
			mock.patch.object(portal_common, "_", side_effect=lambda s: s),
			mock.patch.object(portal_common.frappe, "throw", side_effect=_fake_throw),
		):
			with mock.patch.object(portal_common.frappe, "session", SimpleNamespace(user="Guest")):
				with self.assertRaises(frappe.PermissionError):
					portal_common.require_system_manager()

			with (
				mock.patch.object(portal_common.frappe, "session", SimpleNamespace(user="member@example.com")),
				mock.patch.object(portal_common.frappe, "get_roles", return_value=["Family Portal User"]),
			):
				with self.assertRaises(frappe.PermissionError):
					portal_common.require_system_manager()

			with (
				mock.patch.object(portal_common.frappe, "session", SimpleNamespace(user="admin@example.com")),
				mock.patch.object(portal_common.frappe, "get_roles", return_value=["System Manager", "Family Portal User"]),
				mock.patch.object(portal_common, "resolve_portal_company", return_value=("Test Co", True)),
			):
				self.assertEqual(portal_common.require_system_manager(), "Test Co")

	def test_portal_reexports_portal_rules_whitelisted_endpoints(self):
		expected = [
			"get_automation_rules",
			"check_automation_rule_conflicts",
			"save_automation_rule",
			"delete_automation_rule",
			"toggle_automation_rule",
			"toggle_rule_group",
			"save_rule_group",
			"delete_rule_group",
			"test_automation_rule",
			"preview_automation_rule",
			"apply_rule_to_existing_transactions",
			"apply_automation_rules_to_existing",
		]
		for name in expected:
			self.assertTrue(hasattr(portal, name), f"Missing portal.{name}")
			self.assertTrue(hasattr(portal_rules, name), f"Missing portal_rules.{name}")
			self.assertIs(getattr(portal, name), getattr(portal_rules, name))
			if name != "apply_automation_rules_to_existing":
				self.assertIn(getattr(portal_rules, name), frappe.whitelisted)

	def test_portal_core_and_index_escaping(self):
		app_root = Path(__file__).resolve().parents[1]
		core_js = app_root / "public" / "js" / "portal_core.js"
		script = f"""
const fs = require('fs');
const vm = require('vm');
const ctx = {{ console }};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.runInNewContext(fs.readFileSync({json.dumps(str(core_js))}, 'utf8'), ctx);
const payload = "<script>alert('x')\\\\</script>&\\"";
const out = {{
  esc: ctx.FamilyPortalCore.esc(payload),
  escJs: ctx.FamilyPortalCore.escJs("O'Reilly\\\\nline"),
}};
console.log(JSON.stringify(out));
"""
		proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
		res = json.loads(proc.stdout.strip())
		self.assertIn("&#39;", res["esc"])
		self.assertIn("&lt;script&gt;", res["esc"])
		self.assertIn("&amp;", res["esc"])
		self.assertIn("&quot;", res["esc"])
		self.assertIn("\\&#39;", res["escJs"])
		self.assertIn("\\\\", res["escJs"])

		index_html = (app_root / "www" / "family" / "index.html").read_text()
		self.assertIn(".replace(/'/g, '&#39;')", index_html)
		self.assertIn("function escJsAttr(s)", index_html)
		self.assertIn("portal_core.js", index_html)
		self.assertLess(index_html.index("portal_core.js"), index_html.index("portal_extras.js"))


	def test_plan_mirrored_split_entries_expense_income_and_guards(self):
		from types import SimpleNamespace

		mapping = SimpleNamespace(
			family_company="Ikram Mohammed Shah",
			primary_clearing_account="Due from Ikram Mohammed Shah - FH",
			counterparty_clearing_account="Due to Faisal Household - IMS",
			default_expense_account="General Expenses - IMS",
			default_settlement_account="Personal Bank / Cash - IMS",
		)
		settings = SimpleNamespace(primary_company="Faisal Household", company_mappings=[mapping])
		splits = [
			{"account": "Travel Expenses - FH", "amount": 23676.0},
			{"account": "Due from Ikram Mohammed Shah - FH", "amount": 23676.0},
		]

		with (
			mock.patch.object(portal, "_", side_effect=lambda s: s),
			mock.patch.object(portal.frappe, "get_single", return_value=settings),
			mock.patch.object(portal, "_validate_account_belongs_to") as val_mock,
		):
			exp_plan = portal._plan_mirrored_split_entries("Faisal Household", "Expense", splits)
			self.assertEqual(len(exp_plan), 1)
			self.assertEqual(exp_plan[0]["family_company"], "Ikram Mohammed Shah")
			self.assertEqual(exp_plan[0]["counterparty_account"], "General Expenses - IMS")
			self.assertEqual(exp_plan[0]["direction"], "debit_counterparty")
			self.assertEqual(exp_plan[0]["amount"], 23676.0)
			self.assertEqual(val_mock.call_count, 2)

			inc_plan = portal._plan_mirrored_split_entries("Faisal Household", "Income", splits)
			self.assertEqual(len(inc_plan), 1)
			self.assertEqual(inc_plan[0]["counterparty_account"], "Personal Bank / Cash - IMS")
			self.assertEqual(inc_plan[0]["direction"], "credit_counterparty")

			other_co = portal._plan_mirrored_split_entries("Ikram Mohammed Shah", "Expense", splits)
			self.assertEqual(other_co, [])

		mapping.default_expense_account = ""
		with (
			mock.patch.object(portal, "_", side_effect=lambda s: s),
			mock.patch.object(portal.frappe, "get_single", return_value=settings),
			mock.patch.object(portal, "_validate_account_belongs_to"),
			mock.patch.object(portal.frappe, "throw", side_effect=ValueError("missing default")),
		):
			with self.assertRaises(ValueError):
				portal._plan_mirrored_split_entries("Faisal Household", "Expense", splits)

	def test_create_and_cancel_mirrored_split_entries(self):
		from types import SimpleNamespace

		created_docs = []

		class FakeJE:
			def __init__(self):
				self.name = f"ACC-JV-MIR-{len(created_docs) + 1}"
				self.accounts = []
				self.flags = SimpleNamespace(ignore_permissions=False)
				self.inserted = False
				self.submitted = False
				self.cancelled = False
				self.ignore_linked_doctypes = ()

			def append(self, table, row):
				getattr(self, table).append(row)

			def insert(self):
				self.inserted = True

			def submit(self):
				self.submitted = True

			def cancel(self):
				self.cancelled = True

		def fake_new_doc(doctype):
			self.assertEqual(doctype, "Journal Entry")
			doc = FakeJE()
			created_docs.append(doc)
			return doc

		primary_je = SimpleNamespace(name="ACC-JV-2026-99999")
		planned = [
			{
				"family_company": "Ikram Mohammed Shah",
				"primary_clearing_account": "Due from Ikram Mohammed Shah - FH",
				"counterparty_clearing_account": "Due to Faisal Household - IMS",
				"counterparty_account": "General Expenses - IMS",
				"amount": 23676.0,
				"direction": "debit_counterparty",
			},
			{
				"family_company": "Ikram Mohammed Shah",
				"primary_clearing_account": "Due from Ikram Mohammed Shah - FH",
				"counterparty_clearing_account": "Due to Faisal Household - IMS",
				"counterparty_account": "Personal Bank / Cash - IMS",
				"amount": 500.0,
				"direction": "credit_counterparty",
			},
		]
		with mock.patch.object(portal.frappe, "new_doc", side_effect=fake_new_doc):
			out = portal._create_mirrored_split_entries(primary_je, planned, "2026-04-30", "MAA-SXR FLIGHT")

		self.assertEqual(len(out), 2)
		je_exp, je_inc = created_docs
		self.assertEqual(je_exp.company, "Ikram Mohammed Shah")
		self.assertEqual(je_exp.inter_company_journal_entry_reference, "ACC-JV-2026-99999")
		self.assertTrue(je_exp.flags.ignore_permissions and je_exp.inserted and je_exp.submitted)
		self.assertEqual(je_exp.accounts[0]["account"], "General Expenses - IMS")
		self.assertEqual(je_exp.accounts[0]["debit_in_account_currency"], 23676.0)
		self.assertEqual(je_exp.accounts[1]["account"], "Due to Faisal Household - IMS")
		self.assertEqual(je_exp.accounts[1]["credit_in_account_currency"], 23676.0)

		self.assertEqual(je_inc.accounts[0]["account"], "Due to Faisal Household - IMS")
		self.assertEqual(je_inc.accounts[0]["debit_in_account_currency"], 500.0)
		self.assertEqual(je_inc.accounts[1]["account"], "Personal Bank / Cash - IMS")
		self.assertEqual(je_inc.accounts[1]["credit_in_account_currency"], 500.0)

		doc_map = {d.name: d for d in created_docs}
		with (
			mock.patch.object(portal.frappe, "get_all", return_value=list(doc_map.keys())),
			mock.patch.object(portal.frappe, "get_doc", side_effect=lambda dt, nm: doc_map[nm]),
		):
			cancelled = portal._cancel_mirrored_split_entries("ACC-JV-2026-99999")

		self.assertEqual(len(cancelled), 2)
		for d in created_docs:
			self.assertTrue(d.cancelled)
			self.assertEqual(d.ignore_linked_doctypes, ("Journal Entry",))


	def test_infer_je_details_includes_splits_and_je_lines(self):
		je = frappe._dict(
			name="ACC-JV-2026-03389-1",
			posting_date="2026-06-21",
			user_remark="infinia points redeemed",
			remark="",
			_user_tags="",
		)
		jea_rows = [
			frappe._dict(
				account="Reward Points - HDFC Infinia - FH",
				account_name="Reward Points - HDFC Infinia",
				debit=0,
				credit=35100,
				root_type="Asset",
				account_type="Cash",
				parent_account="Cash In Hand - FH",
			),
			frappe._dict(
				account="Bank - HDFC Ibbu - FH",
				account_name="Bank - HDFC Ibbu",
				debit=33696,
				credit=0,
				root_type="Asset",
				account_type="Bank",
				parent_account="Bank Accounts - FH",
			),
			frappe._dict(
				account="Bank Charges - FH",
				account_name="Bank Charges",
				debit=1404,
				credit=0,
				root_type="Expense",
				account_type="",
				parent_account="Indirect Expenses - FH",
			),
		]
		out = portal._infer_je_details(je, jea_rows, 0)
		self.assertTrue(out["is_split"])
		self.assertEqual(len(out["splits"]), 2)
		self.assertEqual(out["tx_type"], "Transfer")
		self.assertEqual(out["splits"][0]["account"], "Bank - HDFC Ibbu - FH")
		self.assertEqual(out["splits"][0]["amount"], 33696.0)
		self.assertEqual(out["splits"][0]["tx_type"], "Transfer")
		self.assertEqual(out["splits"][1]["account"], "Bank Charges - FH")
		self.assertEqual(out["splits"][1]["amount"], 1404.0)
		self.assertEqual(out["splits"][1]["tx_type"], "Expense")
		self.assertEqual(len(out["je_lines"]), 3)
		self.assertEqual(out["je_lines"][1]["debit"], 33696.0)
		self.assertEqual(out["je_lines"][1]["tx_type"], "Transfer")
		self.assertEqual(out["je_lines"][2]["tx_type"], "Expense")


if __name__ == "__main__":
	unittest.main()
