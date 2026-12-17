import unittest
import frappe
from frappe.tests.utils import FrappeTestCase

from family_erp.api.automation_rules import create_automation_rule_from_tx
from family_erp.api.portal import (
	check_automation_rule_conflicts,
	delete_automation_rule,
	save_automation_rule,
)
from family_erp.utils.rules_engine import find_rule_conflicts


class TestAutomationRulesCRUD(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.created_rules = []
		self.group_name = frappe.db.get_value("Family Rule Group", {"is_active": 1}, "name")
		if not self.group_name:
			grp = frappe.new_doc("Family Rule Group")
			grp.title = "__Test Rule Group__"
			grp.is_active = 1
			grp.flags.ignore_permissions = True
			grp.insert()
			self.group_name = grp.name

	def tearDown(self):
		for rname in reversed(self.created_rules):
			if frappe.db.exists("Family Automation Rule", rname):
				frappe.delete_doc("Family Automation Rule", rname, ignore_permissions=True)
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
