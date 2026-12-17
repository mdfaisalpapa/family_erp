from unittest.mock import patch

import frappe
from frappe.desk.doctype.tag.tag import DocTags
from frappe.tests.utils import FrappeTestCase
from frappe.utils import today

from family_erp.api.automation_rules import (
	apply_automation_rules_to_je,
	create_automation_rule_from_tx,
)
from family_erp.api.portal import (
	check_automation_rule_conflicts,
	delete_automation_rule,
	save_automation_rule,
)
from family_erp.utils.rules_engine import clear_rules_cache, find_rule_conflicts


class TestAutomationRulesCRUD(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.created_rules = []
		self.created_groups = []
		self.created_jes = []
		self.group_name = frappe.db.get_value("Family Rule Group", {"is_active": 1}, "name")
		if not self.group_name:
			grp = frappe.new_doc("Family Rule Group")
			grp.title = "__Test Rule Group__"
			grp.is_active = 1
			grp.flags.ignore_permissions = True
			grp.insert()
			self.group_name = grp.name
			self.created_groups.append(grp.name)

	def tearDown(self):
		for je_name in reversed(self.created_jes):
			if frappe.db.exists("Journal Entry", je_name):
				je = frappe.get_doc("Journal Entry", je_name)
				if je.docstatus == 1:
					je.flags.ignore_permissions = True
					je.cancel()
				frappe.delete_doc("Journal Entry", je_name, ignore_permissions=True, force=True)
		for rname in reversed(self.created_rules):
			if frappe.db.exists("Family Automation Rule", rname):
				frappe.delete_doc("Family Automation Rule", rname, ignore_permissions=True)
		for gname in reversed(self.created_groups):
			if frappe.db.exists("Family Rule Group", gname):
				frappe.delete_doc("Family Rule Group", gname, ignore_permissions=True)
		clear_rules_cache()
		frappe.db.commit()
		super().tearDown()

	def test_find_rule_conflicts_variants(self):
		existing = [
			{
				"name": "R1",
				"title": "Zepto",
				"rule_group": self.group_name,
				"is_active": 1,
				"match_all": 1,
				"triggers": [
					{"trigger_type": "transaction_type", "trigger_value": "Expense", "negated": 0},
					{"trigger_type": "description_contains", "trigger_value": "ZEPTO", "negated": 0},
				],
				"actions": [{"action_type": "set_destination_account", "action_value": "Groceries - FH"}],
			}
		]

		# Exact duplicate (case-insensitive)
		dup = {
			"match_all": 1,
			"triggers": [
				{"trigger_type": "transaction_type", "trigger_value": "expense", "negated": 0},
				{"trigger_type": "description_contains", "trigger_value": "zepto", "negated": 0},
			],
			"actions": [{"action_type": "set_destination_account", "action_value": "Groceries - FH"}],
		}
		res_dup = find_rule_conflicts(dup, existing)
		self.assertEqual(len(res_dup), 1)
		self.assertEqual(res_dup[0]["kind"], "exact_duplicate")

		# Action conflict (substring overlap + different destination)
		conflict = {
			"match_all": 1,
			"triggers": [
				{"trigger_type": "transaction_type", "trigger_value": "Expense", "negated": 0},
				{"trigger_type": "description_contains", "trigger_value": "zepto market", "negated": 0},
			],
			"actions": [{"action_type": "set_destination_account", "action_value": "General expenses - FH"}],
		}
		res_conf = find_rule_conflicts(conflict, existing)
		self.assertEqual(len(res_conf), 1)
		self.assertEqual(res_conf[0]["kind"], "action_conflict")

		# Disjoint by transaction_type
		disjoint = {
			"match_all": 1,
			"triggers": [
				{"trigger_type": "transaction_type", "trigger_value": "Income", "negated": 0},
				{"trigger_type": "description_contains", "trigger_value": "zepto", "negated": 0},
			],
			"actions": [{"action_type": "set_destination_account", "action_value": "Refunds - FH"}],
		}
		self.assertEqual(find_rule_conflicts(disjoint, existing), [])

	def test_save_edit_delete_and_conflict_gate(self):
		payload1 = {
			"title": "__UT Rule Blinkit__",
			"rule_group": self.group_name,
			"is_active": 1,
			"match_all": 1,
			"triggers": [
				{"trigger_type": "transaction_type", "trigger_value": "Expense", "negated": 0},
				{"trigger_type": "description_contains", "trigger_value": "__UT_UNIQUE_TOKEN_123__", "negated": 0},
			],
			"actions": [{"action_type": "add_tag", "action_value": "ut-tag"}],
		}
		r1 = save_automation_rule(payload1, allow_conflicts=0)
		self.assertTrue(r1.get("ok"))
		self.created_rules.append(r1["rule_name"])

		# Duplicate should be gated unless allow_conflicts=1
		r2_gated = save_automation_rule(payload1, allow_conflicts=0)
		self.assertFalse(r2_gated.get("ok"))
		self.assertTrue(r2_gated.get("needs_confirmation"))
		self.assertTrue(len(r2_gated.get("conflicts", [])) >= 1)

		# check_automation_rule_conflicts should report it too
		chk = check_automation_rule_conflicts(payload1)
		self.assertTrue(len(chk.get("conflicts", [])) >= 1)

		# allow_conflicts=1 should succeed
		r2_ok = save_automation_rule(payload1, allow_conflicts=1)
		self.assertTrue(r2_ok.get("ok"))
		self.created_rules.append(r2_ok["rule_name"])

		# Edit first rule
		payload1["name"] = r1["rule_name"]
		payload1["title"] = "__UT Rule Blinkit Edited__"
		r1_edit = save_automation_rule(payload1, allow_conflicts=1)
		self.assertTrue(r1_edit.get("ok"))
		self.assertEqual(frappe.db.get_value("Family Automation Rule", r1["rule_name"], "title"), "__UT Rule Blinkit Edited__")

		# create_automation_rule_from_tx duplicate warning
		tx_dup = create_automation_rule_from_tx(
			title="__UT From TX__",
			match_text="__UT_UNIQUE_TOKEN_123__",
			tags="ut-tag",
			apply_existing=0,
			rule_group=self.group_name,
			allow_conflicts=0,
		)
		self.assertFalse(tx_dup.get("ok"))
		self.assertTrue(tx_dup.get("needs_confirmation"))

		# Delete both
		d1 = delete_automation_rule(r1["rule_name"])
		self.assertTrue(d1.get("ok"))
		d2 = delete_automation_rule(r2_ok["rule_name"])
		self.assertTrue(d2.get("ok"))
		self.created_rules.clear()

	def _make_submitted_je(self, user_remark="__UT JE Remark__"):
		company = frappe.db.get_value("Company", {}, "name")
		accounts = frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "account_type": ["in", ["Bank", "Cash", "Expense Account", ""]]},
			fields=["name", "account_type"],
			limit=10,
		)
		if len(accounts) < 2:
			accounts = frappe.get_all("Account", filters={"company": company, "is_group": 0}, fields=["name"], limit=2)
		acc1, acc2 = accounts[0]["name"], accounts[1]["name"]

		je = frappe.new_doc("Journal Entry")
		je.company = company
		je.posting_date = today()
		je.voucher_type = "Journal Entry"
		je.user_remark = user_remark
		je.append("accounts", {"account": acc1, "debit_in_account_currency": 100, "debit": 100})
		je.append("accounts", {"account": acc2, "credit_in_account_currency": 100, "credit": 100})
		je.flags.ignore_permissions = True
		frappe.flags.skip_family_automation_rules = True
		try:
			je.insert()
			je.submit()
		finally:
			frappe.flags.skip_family_automation_rules = False
		self.created_jes.append(je.name)
		return je

	def test_apply_automation_rules_to_je_inactive_group_and_tokens(self):
		inactive_grp = frappe.new_doc("Family Rule Group")
		inactive_grp.title = "__UT Inactive Group__"
		inactive_grp.is_active = 0
		inactive_grp.flags.ignore_permissions = True
		inactive_grp.insert()
		self.created_groups.append(inactive_grp.name)

		r_inactive = save_automation_rule(
			{
				"title": "__UT Inactive Group Rule__",
				"rule_group": inactive_grp.name,
				"is_active": 1,
				"match_all": 1,
				"triggers": [{"trigger_type": "description_contains", "trigger_value": "__UT_PIPE_BAR__", "negated": 0}],
				"actions": [{"action_type": "add_tag", "action_value": "should-not-apply"}],
			},
			allow_conflicts=1,
		)
		self.assertTrue(r_inactive.get("ok"))
		self.created_rules.append(r_inactive["rule_name"])

		r_pipe_neg = save_automation_rule(
			{
				"title": "__UT Pipe Negated Stop__",
				"rule_group": self.group_name,
				"is_active": 1,
				"match_all": 1,
				"sort_order": 1,
				"stop_processing": 1,
				"triggers": [
					{"trigger_type": "description_contains", "trigger_value": "__UT_PIPE_FOO__ | __UT_PIPE_BAR__", "negated": 0},
					{"trigger_type": "description_contains", "trigger_value": "__UT_EXCLUDED__", "negated": 1},
				],
				"actions": [{"action_type": "add_tag", "action_value": "pipe-matched"}],
			},
			allow_conflicts=1,
		)
		self.assertTrue(r_pipe_neg.get("ok"))
		self.created_rules.append(r_pipe_neg["rule_name"])

		r_after_stop = save_automation_rule(
			{
				"title": "__UT After Stop__",
				"rule_group": self.group_name,
				"is_active": 1,
				"match_all": 1,
				"sort_order": 2,
				"triggers": [{"trigger_type": "description_contains", "trigger_value": "__UT_PIPE_BAR__", "negated": 0}],
				"actions": [{"action_type": "add_tag", "action_value": "after-stop"}],
			},
			allow_conflicts=1,
		)
		self.assertTrue(r_after_stop.get("ok"))
		self.created_rules.append(r_after_stop["rule_name"])
		clear_rules_cache()

		je = self._make_submitted_je(user_remark="Payment __UT_PIPE_BAR__ test")
		matched = apply_automation_rules_to_je(je)
		self.assertEqual(matched, [r_pipe_neg["rule_name"]])
		tags = DocTags("Journal Entry").get_tags(je.name)
		self.assertIn("pipe-matched", tags)
		self.assertNotIn("should-not-apply", tags)
		self.assertNotIn("after-stop", tags)

	def test_apply_automation_rules_to_je_tags_and_description_safe(self):
		r_tags = save_automation_rule(
			{
				"title": "__UT Remove All And Add Tag__",
				"rule_group": self.group_name,
				"is_active": 1,
				"match_all": 1,
				"sort_order": 1,
				"triggers": [{"trigger_type": "description_contains", "trigger_value": "__UT_CLEANUP_TOKEN__", "negated": 0}],
				"actions": [
					{"action_type": "remove_all_tags", "action_value": ""},
					{"action_type": "add_tag", "action_value": "fresh-tag"},
					{"action_type": "set_description", "action_value": "__UT_UPDATED_REMARK__"},
				],
			},
			allow_conflicts=1,
		)
		self.assertTrue(r_tags.get("ok"))
		self.created_rules.append(r_tags["rule_name"])
		clear_rules_cache()

		je = self._make_submitted_je(user_remark="Raw __UT_CLEANUP_TOKEN__ remark")
		orig_accounts = [(row.account, row.debit, row.credit) for row in je.accounts]
		DocTags("Journal Entry").add(je.name, "stale-tag")

		matched = apply_automation_rules_to_je(je)
		self.assertIn(r_tags["rule_name"], matched)

		tags = DocTags("Journal Entry").get_tags(je.name)
		self.assertIn("fresh-tag", tags)
		self.assertNotIn("stale-tag", tags)

		self.assertEqual(je.user_remark, "__UT_UPDATED_REMARK__")
		self.assertEqual(frappe.db.get_value("Journal Entry", je.name, "user_remark"), "__UT_UPDATED_REMARK__")

		reloaded = frappe.get_doc("Journal Entry", je.name)
		self.assertEqual([(row.account, row.debit, row.credit) for row in reloaded.accounts], orig_accounts)
