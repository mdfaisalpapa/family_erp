# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Tenant isolation helpers, Frappe permission_query_conditions, has_permission hooks,
and idempotent family_group backfill for multi-group SaaS isolation.
"""

import frappe

from family_erp.utils.family_group import (
	get_family_group_for_company,
	get_family_groups_for_user,
	get_group_companies,
)

PROPERTY_MANAGER_ROLE = "Property Manager"

RULE_DOCTYPES = (
	"Family Rule Group",
	"Family Automation Rule",
)
PROPERTY_DOCTYPES = (
	"Property",
	"Lease Agreement",
	"Tenant Monthly Bill",
	"TNEB Meter Reading",
)
STATEMENT_DOCTYPES = (
	"Email Statement Log",
	"Statement Email Rule",
)
TENANT_SCOPED_DOCTYPES = RULE_DOCTYPES + PROPERTY_DOCTYPES + STATEMENT_DOCTYPES


def _is_system_manager(user=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return False
	if u == "Administrator":
		return True
	return "System Manager" in set(frappe.get_roles(u))


def _user_global_companies(user):
	if not user or user == "Guest":
		return []
	return frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": "Company", "apply_to_all_doctypes": 1},
		pluck="for_value",
		ignore_permissions=True,
	)


def _user_scoped_property_companies(user):
	if not user or user == "Guest":
		return []
	return list(
		set(
			frappe.get_all(
				"User Permission",
				filters={"user": user, "allow": "Company", "applicable_for": ["in", list(PROPERTY_DOCTYPES)]},
				pluck="for_value",
				ignore_permissions=True,
			)
		)
	)


def get_user_allowed_family_groups(user=None):
	"""Return active Family Group names accessible to `user`, or None if unrestricted (System Manager)."""
	u = user or frappe.session.user
	if not u or u == "Guest":
		return []
	if _is_system_manager(u):
		return None
	groups = set(get_family_groups_for_user(user=u))
	for comp in _user_global_companies(u):
		fg = get_family_group_for_company(comp)
		if fg:
			groups.add(fg.name)
	return sorted(groups)


def get_property_accessible_companies(user=None):
	"""Return list of companies whose Property/Lease/Billing/TNEB records `user` may access,
	or None if unrestricted (System Manager).

	Property Managers are strictly scoped to companies inside their own Family Group(s)
	(plus any explicitly granted scoped User Permissions), preventing cross-tenant leakage.
	"""
	u = user or frappe.session.user
	if not u or u == "Guest":
		return []
	if _is_system_manager(u):
		return None

	roles = set(frappe.get_roles(u))
	allowed = set(_user_global_companies(u))
	if PROPERTY_MANAGER_ROLE in roles:
		for gname in get_family_groups_for_user(user=u):
			fg_head = frappe.db.get_value("Family Group", gname, "head_user")
			has_pm_role_in_group = fg_head == u or bool(
				frappe.db.exists(
					"Family Group Member",
					{
						"parent": gname,
						"parenttype": "Family Group",
						"user": u,
						"status": "Active",
						"role": ["in", ["Property Manager", "Head"]],
					},
				)
			)
			if has_pm_role_in_group:
				allowed.update(get_group_companies(gname))
		# Also honor explicit company-scoped User Permissions assigned to this Property Manager
		allowed.update(_user_scoped_property_companies(u))
	return sorted(allowed)


def has_group_property_access(user=None, company=None):
	"""Return True if `user` has Property Manager (scoped to `company`'s group) or System Manager access."""
	u = user or frappe.session.user
	if not u or u == "Guest":
		return False
	if _is_system_manager(u):
		return True
	roles = set(frappe.get_roles(u))
	if PROPERTY_MANAGER_ROLE not in roles:
		return False
	allowed = get_property_accessible_companies(u)
	if not company:
		return allowed is None or bool(allowed)
	return allowed is None or company in allowed


def _sql_in_list(values):
	return ", ".join(frappe.db.escape(v) for v in values)


def _group_query_condition(doctype, user, company_field=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return "1=0"
	if _is_system_manager(u):
		return ""

	table = f"`tab{doctype}`"
	if company_field and doctype in PROPERTY_DOCTYPES:
		allowed_cos = get_property_accessible_companies(u)
		if allowed_cos is None:
			return ""
		clauses = []
		if allowed_cos:
			clauses.append(f"{table}.`{company_field}` IN ({_sql_in_list(allowed_cos)})")
		return f"({' OR '.join(clauses)})" if clauses else "1=0"

	allowed_groups = get_user_allowed_family_groups(u)
	if allowed_groups is None:
		return ""
	clauses = []
	if allowed_groups:
		clauses.append(f"{table}.`family_group` IN ({_sql_in_list(allowed_groups)})")
	if company_field:
		allowed_cos = set(_user_global_companies(u))
		if allowed_groups:
			for gname in allowed_groups:
				allowed_cos.update(get_group_companies(gname))
		if allowed_cos:
			clauses.append(f"{table}.`{company_field}` IN ({_sql_in_list(sorted(allowed_cos))})")
	return f"({' OR '.join(clauses)})" if clauses else "1=0"


def _check_doc_tenant_permission(doc, user=None, company_field=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return False
	if _is_system_manager(u):
		return True

	dt = getattr(doc, "doctype", None)
	doc_group = getattr(doc, "family_group", None)
	doc_company = getattr(doc, company_field, None) if company_field else None

	# Resolve owner_company from linked property / lease_agreement before fetch_from runs on insert()
	if not doc_company and dt in PROPERTY_DOCTYPES:
		prop_name = getattr(doc, "property", None)
		lease_name = getattr(doc, "lease_agreement", None)
		if not prop_name and lease_name:
			prop_name = frappe.db.get_value("Lease Agreement", lease_name, "property")
			doc_company = frappe.db.get_value("Lease Agreement", lease_name, "owner_company")
		if not doc_company and prop_name:
			doc_company = frappe.db.get_value("Property", prop_name, "owner_company")

	# Fallback for child/linked documents that haven't had family_group populated yet
	if not doc_group and doc_company:
		fg = get_family_group_for_company(doc_company)
		doc_group = fg.name if fg else None

	if dt in PROPERTY_DOCTYPES:
		allowed_cos = get_property_accessible_companies(u)
		if allowed_cos is None:
			return True
		if doc_company and doc_company in allowed_cos:
			return True
		return False

	allowed_groups = get_user_allowed_family_groups(u)
	if allowed_groups is None:
		return True
	if doc_group:
		return doc_group in allowed_groups
	if doc_company:
		allowed_cos = set(_user_global_companies(u))
		for gname in allowed_groups:
			allowed_cos.update(get_group_companies(gname))
		return doc_company in allowed_cos
	return False


# ---- Specific Frappe permission_query_conditions callbacks ----
def rule_group_query_conditions(user=None):
	return _group_query_condition("Family Rule Group", user)


def automation_rule_query_conditions(user=None):
	return _group_query_condition("Family Automation Rule", user)


def family_group_query_conditions(user=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return "1=0"
	if _is_system_manager(u):
		return ""
	allowed_groups = get_user_allowed_family_groups(u)
	if allowed_groups is None:
		return ""
	if not allowed_groups:
		return "1=0"
	return f"`tabFamily Group`.`name` IN ({_sql_in_list(sorted(allowed_groups))})"


def family_group_has_permission(doc, ptype=None, user=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return False
	if _is_system_manager(u):
		return True
	allowed_groups = get_user_allowed_family_groups(u)
	if allowed_groups is None:
		return True
	return bool(getattr(doc, "name", None) and doc.name in allowed_groups)


def property_query_conditions(user=None):
	return _group_query_condition("Property", user, company_field="owner_company")


def lease_agreement_query_conditions(user=None):
	return _group_query_condition("Lease Agreement", user, company_field="owner_company")


def tenant_bill_query_conditions(user=None):
	return _group_query_condition("Tenant Monthly Bill", user, company_field="owner_company")


def tneb_reading_query_conditions(user=None):
	return _group_query_condition("TNEB Meter Reading", user, company_field="owner_company")


def email_statement_log_query_conditions(user=None):
	return _group_query_condition("Email Statement Log", user, company_field="company")


def statement_email_rule_query_conditions(user=None):
	return _group_query_condition("Statement Email Rule", user, company_field="company")


def parser_template_query_conditions(user=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return "1=0"
	if _is_system_manager(u):
		return ""
	allowed_groups = get_user_allowed_family_groups(u) or []
	base = "(`tabStatement Parser Template`.`family_group` IS NULL OR `tabStatement Parser Template`.`family_group` = '')"
	if allowed_groups:
		return f"({base} OR `tabStatement Parser Template`.`family_group` IN ({_sql_in_list(allowed_groups)}))"
	return base


# ---- Specific Frappe has_permission callbacks ----
def rule_has_permission(doc, ptype="read", user=None):
	return _check_doc_tenant_permission(doc, user=user)


def property_has_permission(doc, ptype="read", user=None):
	return _check_doc_tenant_permission(doc, user=user, company_field="owner_company")


def statement_has_permission(doc, ptype="read", user=None):
	return _check_doc_tenant_permission(doc, user=user, company_field="company")


def parser_template_has_permission(doc, ptype="read", user=None):
	u = user or frappe.session.user
	if not u or u == "Guest":
		return False
	if _is_system_manager(u):
		return True
	fg = getattr(doc, "family_group", None)
	if not fg:
		return ptype in ("read", "select")
	return fg in (get_user_allowed_family_groups(u) or [])


# ---- Automatic family_group tagging on insert/validate ----
def auto_set_family_group_on_doc(doc, method=None):
	"""Automatically stamp `doc.family_group` when blank, and validate against the owning
	company/rule_group when already set (prevents cross-tenant spoofing via Desk/API)."""
	if not doc or not hasattr(doc, "family_group"):
		return
	dt = getattr(doc, "doctype", None)
	comp = None
	expected_group = None
	if dt in PROPERTY_DOCTYPES:
		comp = getattr(doc, "owner_company", None)
		if not comp and getattr(doc, "property", None):
			comp = frappe.db.get_value("Property", doc.property, "owner_company")
	elif dt in STATEMENT_DOCTYPES:
		comp = getattr(doc, "company", None)
	elif dt == "Family Automation Rule" and getattr(doc, "rule_group", None):
		expected_group = frappe.db.get_value("Family Rule Group", doc.rule_group, "family_group")

	if not expected_group and comp:
		fg = get_family_group_for_company(comp)
		expected_group = fg.name if fg else None

	if doc.family_group:
		if expected_group and doc.family_group != expected_group:
			frappe.throw(
				frappe._("Family Group '{0}' does not match the owning record's Family Group ('{1}').").format(
					doc.family_group, expected_group
				),
				frappe.PermissionError,
			)
		return

	if expected_group:
		doc.family_group = expected_group
		return

	groups = get_family_groups_for_user(frappe.session.user)
	if len(groups) == 1:
		doc.family_group = groups[0]


def backfill_family_group_links():
	"""Idempotently populate `family_group` on existing rows across all 8 tenant-scoped DocTypes."""
	stats = {}
	if not frappe.db.table_exists("Family Group"):
		return stats

	active_groups = frappe.get_all(
		"Family Group",
		filters={"is_active": 1},
		pluck="name",
		ignore_permissions=True,
	)
	default_group = active_groups[0] if len(active_groups) == 1 else None

	comp_to_group = {}
	for gname in active_groups:
		for c in get_group_companies(gname):
			comp_to_group.setdefault(c, gname)

	# 1. Company-owned DocTypes
	for dt, cfield in (
		("Property", "owner_company"),
		("Lease Agreement", "owner_company"),
		("Tenant Monthly Bill", "owner_company"),
		("TNEB Meter Reading", "owner_company"),
		("Email Statement Log", "company"),
		("Statement Email Rule", "company"),
	):
		if not frappe.db.table_exists(dt) or not frappe.db.has_column(dt, "family_group"):
			continue
		rows = frappe.db.sql(
			f"SELECT name, `{cfield}` AS comp FROM `tab{dt}` WHERE family_group IS NULL OR family_group = ''",
			as_dict=True,
		)
		updated = 0
		for r in rows:
			gname = comp_to_group.get(r.comp) or default_group
			if gname:
				frappe.db.set_value(dt, r.name, "family_group", gname, update_modified=False)
				updated += 1
		stats[dt] = updated

	# 2. Rule Groups & Automation Rules
	for dt in RULE_DOCTYPES:
		if not frappe.db.table_exists(dt) or not frappe.db.has_column(dt, "family_group"):
			continue
		rows = frappe.db.sql(
			f"SELECT name FROM `tab{dt}` WHERE family_group IS NULL OR family_group = ''",
			as_dict=True,
		)
		updated = 0
		for r in rows:
			gname = default_group
			if dt == "Family Automation Rule" and not gname:
				rg = frappe.db.get_value("Family Automation Rule", r.name, "rule_group")
				if rg:
					gname = frappe.db.get_value("Family Rule Group", rg, "family_group")
			if gname:
				frappe.db.set_value(dt, r.name, "family_group", gname, update_modified=False)
				updated += 1
		stats[dt] = updated

	frappe.db.commit()
	return stats
