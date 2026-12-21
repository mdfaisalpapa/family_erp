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


if __name__ == "__main__":
	unittest.main()
