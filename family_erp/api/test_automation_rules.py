import types
import unittest
from unittest.mock import patch
import frappe
from family_erp.api.automation_rules import _load_active_rules, _rule_matches_je, _trigger_matches
from family_erp.utils.tags import parse_tags


class TestAutomationRules(unittest.TestCase):
	def _make_je(self, user_remark="", remark="", name="ACC-JV-0001", accounts=None):
		acc_rows = []
		for a in (accounts or []):
			if isinstance(a, dict):
				acc_rows.append(types.SimpleNamespace(**a))
			else:
				acc_rows.append(types.SimpleNamespace(account=a, credit=100, debit=0))
		return types.SimpleNamespace(
			user_remark=user_remark,
			remark=remark,
			name=name,
			accounts=acc_rows,
		)

	def test_parse_tags_deduplicates_and_strips(self):
		self.assertEqual(parse_tags(" food, Groceries , food , "), ["food", "Groceries"])
		self.assertEqual(parse_tags(["a", " b ", "a", ""]), ["a", "b"])
		self.assertEqual(parse_tags("x\ny,x", split_newlines=True), ["x", "y"])

	def test_trigger_operators(self):
		je = self._make_je(user_remark="Swiggy Order 123", accounts=["HDFC Bank - FH"])
		self.assertTrue(_trigger_matches(je, "description_contains", "swiggy"))
		self.assertTrue(_trigger_matches(je, "description_starts", "Swiggy"))
		self.assertFalse(_trigger_matches(je, "description_starts", "Order"))
		self.assertTrue(_trigger_matches(je, "description_ends", "123"))
		self.assertTrue(_trigger_matches(je, "description_is", "swiggy order 123"))
		self.assertFalse(_trigger_matches(je, "description_is", "swiggy"))
		self.assertTrue(_trigger_matches(je, "source_account_is", "HDFC Bank - FH"))
		self.assertFalse(_trigger_matches(je, "source_account_is", "ICICI Bank - FH"))

	def test_rule_matches_all_vs_any(self):
		je = self._make_je(user_remark="Uber Ride", accounts=["HDFC Bank - FH"])
		triggers = [
			{"trigger_type": "description_contains", "trigger_value": "uber"},
			{"trigger_type": "source_account_is", "trigger_value": "ICICI Bank - FH"},
		]
		self.assertFalse(_rule_matches_je(je, triggers, match_all=1))
		self.assertTrue(_rule_matches_je(je, triggers, match_all=0))

	def test_finding_a_source_vs_destination_account(self):
		je = self._make_je(
			accounts=[
				{"account": "HDFC Bank - FH", "credit_in_account_currency": 500, "debit_in_account_currency": 0},
				{"account": "Groceries - FH", "credit_in_account_currency": 0, "debit_in_account_currency": 500},
			]
		)
		self.assertTrue(_trigger_matches(je, "source_account_is", "HDFC Bank - FH"))
		self.assertFalse(_trigger_matches(je, "destination_account_is", "HDFC Bank - FH"))
		self.assertTrue(_trigger_matches(je, "destination_account_is", "Groceries - FH"))
		self.assertFalse(_trigger_matches(je, "source_account_is", "Groceries - FH"))

	def test_finding_b_description_ignores_je_name(self):
		je = self._make_je(user_remark="Coffee Shop", name="ACC-JV-2026-0001")
		self.assertFalse(_trigger_matches(je, "description_contains", "ACC-JV"))
		self.assertTrue(_trigger_matches(je, "description_contains", "coffee"))

	def test_finding_d_load_active_rules_filters_inactive_groups(self):
		with patch.object(frappe, "get_all", return_value=[]) as mock_get_all:
			self.assertEqual(_load_active_rules(), [])
			mock_get_all.assert_called_once_with(
				"Family Rule Group",
				filters={"is_active": 1},
				pluck="name",
			)
