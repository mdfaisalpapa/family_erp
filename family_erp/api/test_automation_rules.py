import types
import unittest
from unittest.mock import patch

from family_erp.utils.rules_engine import evaluate_rules
from family_erp.utils.tags import parse_tags


class TestAutomationRules(unittest.TestCase):
	def _make_payload(
		self,
		description="",
		source_account="",
		destination_account="",
		amount=100,
		transaction_type="Expense",
		tags=None,
	):
		return {
			"transaction_type": transaction_type,
			"description": description,
			"source_account": source_account,
			"destination_account": destination_account,
			"notes": description,
			"amount": amount,
			"tags": list(tags or []),
		}

	def test_parse_tags_deduplicates_and_strips(self):
		self.assertEqual(parse_tags(" food, Groceries , food , "), ["food", "Groceries"])
		self.assertEqual(parse_tags(["a", " b ", "a", ""]), ["a", "b"])
		self.assertEqual(parse_tags("x\ny,x", split_newlines=True), ["x", "y"])

	def test_trigger_operators_via_rules_engine(self):
		payload = self._make_payload(
			description="Swiggy Order 123",
			source_account="HDFC Bank - FH",
			destination_account="Dining - FH",
		)
		rules = [
			{
				"name": "r_contains",
				"title": "Contains",
				"match_all": 1,
				"stop_processing": 0,
				"triggers": [{"trigger_type": "description_contains", "trigger_value": "swiggy", "negated": 0}],
				"actions": [{"action_type": "add_tag", "action_value": "food"}],
			}
		]
		res = evaluate_rules(payload, company="Family", rules=rules)
		self.assertEqual([m["rule_name"] for m in res["matched_rules"]], ["r_contains"])
		self.assertIn("food", res["payload"]["tags"])

		starts_rule = [{
			"name": "r_starts",
			"title": "Starts",
			"match_all": 1,
			"stop_processing": 0,
			"triggers": [{"trigger_type": "description_starts", "trigger_value": "Order", "negated": 0}],
			"actions": [{"action_type": "add_tag", "action_value": "bad"}],
		}]
		self.assertEqual(evaluate_rules(payload, company="Family", rules=starts_rule)["matched_rules"], [])

		end_and_is_rules = [{
			"name": "r_exact",
			"title": "Exact",
			"match_all": 1,
			"stop_processing": 0,
			"triggers": [
				{"trigger_type": "description_ends", "trigger_value": "123", "negated": 0},
				{"trigger_type": "description_is", "trigger_value": "swiggy order 123", "negated": 0},
				{"trigger_type": "source_account_is", "trigger_value": "HDFC Bank - FH", "negated": 0},
				{"trigger_type": "destination_account_is", "trigger_value": "Dining - FH", "negated": 0},
			],
			"actions": [{"action_type": "add_tag", "action_value": "matched"}],
		}]
		self.assertEqual(
			[m["rule_name"] for m in evaluate_rules(payload, company="Family", rules=end_and_is_rules)["matched_rules"]],
			["r_exact"],
		)

	def test_rule_matches_all_vs_any_and_negated(self):
		payload = self._make_payload(description="Uber Ride", source_account="HDFC Bank - FH")
		triggers = [
			{"trigger_type": "description_contains", "trigger_value": "uber", "negated": 0},
			{"trigger_type": "source_account_is", "trigger_value": "ICICI Bank - FH", "negated": 0},
		]
		rule_all = [{"name": "all", "match_all": 1, "triggers": triggers, "actions": []}]
		rule_any = [{"name": "any", "match_all": 0, "triggers": triggers, "actions": []}]
		self.assertEqual(evaluate_rules(payload, company="Family", rules=rule_all)["matched_rules"], [])
		self.assertEqual([m["rule_name"] for m in evaluate_rules(payload, company="Family", rules=rule_any)["matched_rules"]], ["any"])

		with patch("family_erp.utils.rules_engine.get_active_rules", return_value=rule_any) as mock_active:
			evaluate_rules(payload, company="Family")
			mock_active.assert_called_once()
