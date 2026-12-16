import types
import unittest
from family_erp.api.automation_rules import _rule_matches_je, _trigger_matches
from family_erp.utils.tags import parse_tags


class TestAutomationRules(unittest.TestCase):
	def _make_je(self, user_remark="", remark="", name="ACC-JV-0001", accounts=None):
		acc_rows = [types.SimpleNamespace(account=a) for a in (accounts or [])]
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
