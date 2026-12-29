# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Cross-tenant isolation & negative security tests for Option B (`Family Group`)."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


class TestTenantIsolation(unittest.TestCase):
	def _mock_env(self, user_groups, user_global_cos, user_scoped_cos, roles, group_cos_map, comp_to_group):
		"""Return a dict of patches simulating two isolated Family Groups (Group A & Group B)."""
		from family_erp.setup import tenant_permissions as tp

		def _get_roles(u):
			return roles.get(u, ["Family Portal User"])

		def _get_all(doctype, filters=None, pluck=None, ignore_permissions=False, **kwargs):
			filters = filters or {}
			if doctype == "User Permission":
				u = filters.get("user")
				if filters.get("apply_to_all_doctypes") == 1:
					return list(user_global_cos.get(u, []))
				if "applicable_for" in filters:
					return list(user_scoped_cos.get(u, []))
			return []

		def _get_fg_for_co(comp):
			gn = comp_to_group.get(comp)
			return SimpleNamespace(name=gn) if gn else None

		return {
			"tp": tp,
			"get_roles": _get_roles,
			"get_all": _get_all,
			"get_fg_for_co": _get_fg_for_co,
			"get_groups_for_user": lambda user=None: list(user_groups.get(user, [])),
			"get_group_companies": lambda g: list(group_cos_map.get(g, [])),
		}

	def test_group_a_user_cannot_access_group_b_docs(self):
		from family_erp.setup import tenant_permissions as tp

		env = self._mock_env(
			user_groups={"user_a@test.com": ["Group A"], "pm_a@test.com": ["Group A"], "admin@test.com": []},
			user_global_cos={"user_a@test.com": ["Co A1"], "pm_a@test.com": ["Co A1"]},
			user_scoped_cos={"pm_a@test.com": ["Co A2"]},
			roles={
				"user_a@test.com": ["Family Portal User"],
				"pm_a@test.com": ["Family Portal User", "Property Manager"],
				"admin@test.com": ["System Manager"],
			},
			group_cos_map={"Group A": ["Co A1", "Co A2"], "Group B": ["Co B1", "Co B2"]},
			comp_to_group={"Co A1": "Group A", "Co A2": "Group A", "Co B1": "Group B", "Co B2": "Group B"},
		)
		mock_frappe = MagicMock()
		mock_frappe.session.user = "user_a@test.com"
		mock_frappe.get_roles.side_effect = env["get_roles"]
		mock_frappe.get_all.side_effect = env["get_all"]
		mock_frappe.db.escape.side_effect = lambda s: f"'{s}'"

		with (
			patch.object(tp, "frappe", mock_frappe),
			patch.object(tp, "get_family_groups_for_user", side_effect=env["get_groups_for_user"]),
			patch.object(tp, "get_group_companies", side_effect=env["get_group_companies"]),
			patch.object(tp, "get_family_group_for_company", side_effect=env["get_fg_for_co"]),
		):
			# Regular member A: allowed Group A, denied Group B
			self.assertTrue(tp.rule_has_permission(SimpleNamespace(doctype="Family Automation Rule", family_group="Group A"), user="user_a@test.com"))
			self.assertFalse(tp.rule_has_permission(SimpleNamespace(doctype="Family Automation Rule", family_group="Group B"), user="user_a@test.com"))
			self.assertTrue(tp.statement_has_permission(SimpleNamespace(doctype="Email Statement Log", family_group="Group A", company="Co A1"), user="user_a@test.com"))
			self.assertFalse(tp.statement_has_permission(SimpleNamespace(doctype="Email Statement Log", family_group="Group B", company="Co B1"), user="user_a@test.com"))
			self.assertFalse(tp.property_has_permission(SimpleNamespace(doctype="Property", family_group="Group B", owner_company="Co B1"), user="user_a@test.com"))

			# Property Manager in Group A: allowed Co A1 & Co A2, strictly BLOCKED from Group B (Co B1/Co B2)
			self.assertTrue(tp.has_group_property_access(user="pm_a@test.com", company="Co A1"))
			self.assertTrue(tp.has_group_property_access(user="pm_a@test.com", company="Co A2"))
			self.assertFalse(tp.has_group_property_access(user="pm_a@test.com", company="Co B1"))
			self.assertFalse(tp.property_has_permission(SimpleNamespace(doctype="Property", family_group="Group B", owner_company="Co B1"), user="pm_a@test.com"))
			self.assertTrue(tp.property_has_permission(SimpleNamespace(doctype="Property", family_group="Group A", owner_company="Co A2"), user="pm_a@test.com"))

			# Guest gets denied everywhere
			self.assertEqual(tp.property_query_conditions(user="Guest"), "1=0")
			self.assertFalse(tp.rule_has_permission(SimpleNamespace(doctype="Family Rule Group", family_group="Group A"), user="Guest"))

			# System Manager is unrestricted
			self.assertEqual(tp.property_query_conditions(user="admin@test.com"), "")
			self.assertTrue(tp.property_has_permission(SimpleNamespace(doctype="Property", family_group="Group B", owner_company="Co B1"), user="admin@test.com"))

			# Query condition includes Group A and excludes Group B
			q = tp.property_query_conditions(user="pm_a@test.com")
			self.assertIn("'Group A'", q)
			self.assertIn("'Co A2'", q)
			self.assertNotIn("Group B", q)
			self.assertNotIn("Co B1", q)

	def test_fx_cache_key_scoped_by_family_group(self):
		from family_erp.api import tier2

		with patch("family_erp.utils.family_group.get_family_group_for_company") as mock_fg:
			mock_fg.side_effect = lambda c: SimpleNamespace(name="Group A") if c == "Co A1" else SimpleNamespace(name="Group B")
			self.assertEqual(tier2._fx_cache_key("Co A1"), "family_erp_fx_rates_inr::Group A")
			self.assertEqual(tier2._fx_cache_key("Co B1"), "family_erp_fx_rates_inr::Group B")
			self.assertNotEqual(tier2._fx_cache_key("Co A1"), tier2._fx_cache_key("Co B1"))

	def test_rules_engine_cache_key_scoped_by_family_group(self):
		from family_erp.utils import rules_engine

		self.assertEqual(rules_engine._rules_cache_key("Group A"), "family_erp:active_automation_rules::Group A")
		self.assertEqual(rules_engine._rules_cache_key("Group B"), "family_erp:active_automation_rules::Group B")
		self.assertNotEqual(rules_engine._rules_cache_key("Group A"), rules_engine._rules_cache_key("Group B"))

	def test_portal_rules_blocks_cross_group_edit(self):
		import frappe
		from family_erp.api import portal_rules

		def _raise_throw(msg, exc=None):
			raise (exc or frappe.ValidationError)(msg)

		with patch.object(portal_rules, "frappe") as mock_frappe, patch.object(portal_rules, "_", side_effect=lambda s: s):
			mock_frappe.PermissionError = frappe.PermissionError
			mock_frappe.throw.side_effect = _raise_throw
			with self.assertRaises(frappe.PermissionError):
				portal_rules._assert_doc_in_group(
					SimpleNamespace(family_group="Group B"),
					"Group A",
					label="automation rule",
				)
			# Same group allowed
			portal_rules._assert_doc_in_group(
				SimpleNamespace(family_group="Group A"),
				"Group A",
				label="automation rule",
			)
			# Blank family_group must fail closed for tenant-scoped caller
			with self.assertRaises(frappe.PermissionError):
				portal_rules._assert_doc_in_group(
					SimpleNamespace(family_group=""),
					"Group A",
					label="automation rule",
				)
			with self.assertRaises(frappe.PermissionError):
				portal_rules._assert_doc_in_group(
					SimpleNamespace(family_group=None),
					"Group A",
					label="automation rule",
				)

	def test_revoked_member_not_head_manageable_and_multi_member_consent(self):
		from family_erp.utils import family_group as fg_mod

		fake_fg = SimpleNamespace(
			name="Group A",
			is_active=1,
			head_user="head@a.com",
			primary_company="Co Head",
			company_mappings=[
				SimpleNamespace(family_company="Co Revoked"),
				SimpleNamespace(family_company="Co Shared"),
				SimpleNamespace(family_company="Co Unmanaged"),
			],
			members=[
				SimpleNamespace(user="head@a.com", company="Co Head", role="Head", status="Active", can_head_manage=1),
				SimpleNamespace(user="rev@a.com", company="Co Revoked", role="Member Editor", status="Revoked", can_head_manage=0),
				SimpleNamespace(user="m1@a.com", company="Co Shared", role="Member Editor", status="Active", can_head_manage=0),
				SimpleNamespace(user="m2@a.com", company="Co Shared", role="Member Editor", status="Active", can_head_manage=1),
			],
		)
		mock_frappe = MagicMock()
		mock_frappe.get_doc.return_value = fake_fg
		with (
			patch.object(fg_mod, "frappe", mock_frappe),
			patch.object(fg_mod, "_group_doctype_ready", return_value=True),
			patch.object(fg_mod, "get_family_groups_for_user", return_value=["Group A"]),
		):
			allowed = fg_mod.get_head_manageable_companies("head@a.com")
		self.assertIn("Co Head", allowed)
		self.assertIn("Co Unmanaged", allowed)
		self.assertNotIn("Co Revoked", allowed)
		self.assertNotIn("Co Shared", allowed)

	def test_auto_set_family_group_blocks_spoofing(self):
		import frappe
		from family_erp.setup import tenant_permissions as tp

		mock_frappe = MagicMock()
		mock_frappe.PermissionError = frappe.PermissionError
		mock_frappe._ = lambda s: s
		mock_frappe.throw.side_effect = lambda msg, exc=None: (_ for _ in ()).throw((exc or frappe.ValidationError)(msg))
		doc = SimpleNamespace(doctype="Property", owner_company="Co A1", family_group="Group B")
		with (
			patch.object(tp, "frappe", mock_frappe),
			patch.object(tp, "get_family_group_for_company", return_value=SimpleNamespace(name="Group A")),
		):
			with self.assertRaises(frappe.PermissionError):
				tp.auto_set_family_group_on_doc(doc)

	def test_parser_preview_file_authorization(self):
		import frappe
		from family_erp.api import parser_templates as pt

		mock_frappe = MagicMock()
		mock_frappe.PermissionError = frappe.PermissionError
		mock_frappe.DoesNotExistError = frappe.DoesNotExistError
		mock_frappe.ValidationError = frappe.ValidationError
		mock_frappe.session.user = "head_a@test.com"
		mock_frappe.throw.side_effect = lambda msg, exc=None: (_ for _ in ()).throw((exc or frappe.ValidationError)(msg))
		mock_frappe.db.exists.return_value = True
		mock_frappe.has_permission.return_value = False
		mock_frappe.get_doc.return_value = SimpleNamespace(
			file_name="stmt.pdf",
			owner="head_b@test.com",
			attached_to_doctype="Email Statement Log",
			attached_to_name="LOG-B1",
			get_content=lambda: b"%PDF-secret",
		)
		mock_frappe.db.get_value.return_value = "Group B"

		with patch.object(pt, "frappe", mock_frappe), patch.object(pt, "_", side_effect=lambda s: s):
			with self.assertRaises(frappe.PermissionError):
				pt._authorize_preview_file("/private/files/stmt.pdf", is_sm=False, target_group="Group A")

			# Non-PDF rejected even for System Manager
			mock_frappe.get_doc.return_value = SimpleNamespace(
				file_name="secrets.csv",
				owner="head_b@test.com",
				attached_to_doctype=None,
				attached_to_name=None,
				get_content=lambda: b"a,b",
			)
			with self.assertRaises(frappe.ValidationError):
				pt._authorize_preview_file("/private/files/secrets.csv", is_sm=True, target_group=None)

	def test_require_rules_manager_allows_head_on_member_company(self):
		from family_erp.api import portal_common as pc

		mock_frappe = MagicMock()
		mock_frappe.session.user = "head@a.com"
		mock_frappe.get_roles.return_value = ["Family Portal User"]
		with (
			patch.object(pc, "frappe", mock_frappe),
			patch.object(pc, "resolve_portal_company", return_value=("Co Member", True)),
			patch("family_erp.utils.family_group.get_group_primary_company", return_value="Co Head"),
			patch("family_erp.utils.family_group.get_family_group_for_company", return_value=SimpleNamespace(name="Group A")),
			patch("family_erp.utils.family_group.is_group_head", return_value=True),
		):
			self.assertEqual(pc.require_rules_manager(), "Co Member")

	def test_family_transaction_rejects_clearing_account_as_funding_or_counterparty(self):
		import frappe
		from family_erp.family_erp.doctype.family_transaction.family_transaction import FamilyTransaction

		ft = FamilyTransaction.__new__(FamilyTransaction)
		ft.primary_company = "Faisal Household"
		ft.family_company = "Saira Banu"
		ft.funding_account = "Due from Saira Banu - FH"
		ft.counterparty_account = "General Expenses - SB"

		mock_frappe = MagicMock()
		mock_frappe.ValidationError = frappe.ValidationError
		mock_frappe.throw.side_effect = lambda msg, exc=None: (_ for _ in ()).throw((exc or frappe.ValidationError)(msg))
		mock_frappe.db.get_value.side_effect = lambda dt, name, fields, as_dict=True: (
			SimpleNamespace(company="Faisal Household", is_group=0)
			if name == "Due from Saira Banu - FH"
			else SimpleNamespace(company="Saira Banu", is_group=0)
		)
		with (
			patch("family_erp.family_erp.doctype.family_transaction.family_transaction.frappe", mock_frappe),
			patch("family_erp.family_erp.doctype.family_transaction.family_transaction._", side_effect=lambda s: s),
		):
			with self.assertRaises(frappe.ValidationError):
				ft.validate_accounts()

			ft.funding_account = "Credit Card - Hdfc Infinia - FH"
			ft.counterparty_account = "Due to Faisal Household - SB"
			with self.assertRaises(frappe.ValidationError):
				ft.validate_accounts()

	def test_sbi_unipay_no_hardcoded_personal_hints(self):
		from family_erp.tasks.parsers import sbi_unipay

		self.assertEqual(sbi_unipay.DEFAULT_FROM_OWNER_HINTS, {})
		self.assertEqual(
			sbi_unipay.match_unipay_from_account(
				["Bank - SBI A", "Bank - SBI B"],
				recipient_email="someone@example.com",
			),
			"",
		)

	def test_inbound_alias_routing_and_starter_pack(self):
		from family_erp.api import groups as groups_mod

		self.assertGreaterEqual(len(groups_mod.STARTER_INDIA_RULES), 5)
		for rule in groups_mod.STARTER_INDIA_RULES:
			self.assertTrue(rule.get("title"))
			self.assertTrue(rule.get("triggers"))
			self.assertTrue(rule.get("actions"))

		mock_frappe = MagicMock()
		mock_frappe.db.table_exists.return_value = True
		mock_frappe.db.get_value.side_effect = (
			lambda dt, flt, fn: "Faisal Household" if flt.get("slug") == "faisal-household" else None
		)
		mock_frappe.get_doc.return_value = SimpleNamespace(name="Faisal Household", slug="faisal-household")
		with patch.object(groups_mod, "frappe", mock_frappe):
			fg = groups_mod.resolve_group_by_inbound_alias("Statement Bot <faisal-household+hdfc@in.familyerp.local>")
			self.assertIsNotNone(fg)
			self.assertEqual(fg.name, "Faisal Household")
			self.assertIsNone(groups_mod.resolve_group_by_inbound_alias("unknown@in.familyerp.local"))
			self.assertIsNone(groups_mod.resolve_group_by_inbound_alias("not-an-email"))


if __name__ == "__main__":
	unittest.main()
