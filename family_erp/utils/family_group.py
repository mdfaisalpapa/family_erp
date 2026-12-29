# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Central multi-tenant `Family Group` resolver with backward-compatible fallback
to the legacy single-record `Family Accounting Settings` DocType.
"""

import secrets

import frappe
from frappe.utils import today


def _group_doctype_ready():
	try:
		return bool(frappe.db.table_exists("Family Group"))
	except Exception:
		return False


def get_family_group_for_company(company):
	"""Return the active `Family Group` doc owning or containing `company`, or None."""
	comp = str(company or "").strip()
	if not comp or not _group_doctype_ready():
		return None
	name = frappe.db.get_value(
		"Family Group",
		{"primary_company": comp, "is_active": 1},
		"name",
	)
	if not name:
		name = frappe.db.sql(
			"""SELECT fg.name
			   FROM `tabFamily Group` fg
			   INNER JOIN `tabFamily Company Mapping` m
			     ON m.parent = fg.name AND m.parenttype = 'Family Group'
			   WHERE fg.is_active = 1 AND m.family_company = %s
			   LIMIT 1""",
			(comp,),
			pluck=True,
		)
		name = name[0] if name else None
	if not name:
		name = frappe.db.sql(
			"""SELECT fg.name
			   FROM `tabFamily Group` fg
			   INNER JOIN `tabFamily Group Member` mb
			     ON mb.parent = fg.name AND mb.parenttype = 'Family Group'
			   WHERE fg.is_active = 1 AND mb.status = 'Active' AND mb.company = %s
			   LIMIT 1""",
			(comp,),
			pluck=True,
		)
		name = name[0] if name else None
	return frappe.get_doc("Family Group", name) if name else None


def get_family_groups_for_user(user=None):
	"""Return list of active `Family Group` names where `user` is Head or an Active member."""
	u = user or frappe.session.user
	if not u or u == "Guest" or not _group_doctype_ready():
		return []
	names = set(
		frappe.get_all(
			"Family Group",
			filters={"head_user": u, "is_active": 1},
			pluck="name",
			ignore_permissions=True,
		)
	)
	member_parents = frappe.db.sql(
		"""SELECT fg.name
		   FROM `tabFamily Group` fg
		   INNER JOIN `tabFamily Group Member` mb
		     ON mb.parent = fg.name AND mb.parenttype = 'Family Group'
		   WHERE fg.is_active = 1 AND mb.status = 'Active' AND mb.user = %s""",
		(u,),
		pluck=True,
	)
	names.update(member_parents)
	return sorted(names)


def get_family_group_for_user(user=None):
	"""Return the first active `Family Group` doc for `user`, or None."""
	groups = get_family_groups_for_user(user=user)
	return frappe.get_doc("Family Group", groups[0]) if groups else None


def get_group_primary_company(company=None):
	"""Resolve the Head/primary company for `company` (falling back to Family Accounting Settings)."""
	if company:
		fg = get_family_group_for_company(company)
		if fg and fg.primary_company:
			return fg.primary_company
	try:
		settings = frappe.get_single("Family Accounting Settings")
		return settings.primary_company or ""
	except Exception:
		return ""


def get_group_settings_for_company(company=None):
	"""Return active `Family Group` doc for `company` (or legacy `Family Accounting Settings` singleton).

	Both expose `.primary_company`, `.statement_email_account`, `.company_mappings`,
	and `.statement_forwarders` with identical child table schemas.
	"""
	if company:
		fg = get_family_group_for_company(company)
		if fg:
			return fg
	return frappe.get_single("Family Accounting Settings")


def get_all_active_family_groups():
	"""Return list of all active `Family Group` docs (empty list if DocType not migrated)."""
	if not _group_doctype_ready():
		return []
	names = frappe.get_all("Family Group", filters={"is_active": 1}, pluck="name", ignore_permissions=True)
	return [frappe.get_doc("Family Group", n) for n in names]


def get_all_group_primary_companies():
	"""Return primary companies across all active Family Groups (falling back to singleton)."""
	groups = get_all_active_family_groups()
	if groups:
		return [g.primary_company for g in groups if g.primary_company]
	primary = get_group_primary_company()
	return [primary] if primary else []


def get_group_companies(family_group):
	"""Return deduplicated list `[primary_company, *mapped_member_companies]` for a `Family Group` doc or name."""
	fg = frappe.get_doc("Family Group", family_group) if isinstance(family_group, str) else family_group
	if not fg:
		return []
	seen = []
	for c in [fg.primary_company] + [m.family_company for m in (fg.company_mappings or [])] + [mb.company for mb in (fg.members or []) if mb.status == "Active"]:
		if c and c not in seen:
			seen.append(c)
	return seen


def get_company_mapping(primary_company, family_company):
	"""Return the `Family Company Mapping` row linking `primary_company` and `family_company`, or None."""
	fg = get_family_group_for_company(primary_company)
	if fg and fg.primary_company == primary_company:
		for m in fg.company_mappings or []:
			if m.family_company == family_company:
				return m
	try:
		settings = frappe.get_single("Family Accounting Settings")
		if settings.primary_company == primary_company:
			for m in settings.company_mappings or []:
				if m.family_company == family_company:
					return m
	except Exception:
		pass
	return None


def is_group_head(user, family_group):
	"""Return True if `user` is the Head of `family_group`."""
	if not user or user == "Guest" or not family_group:
		return False
	fg = frappe.get_doc("Family Group", family_group) if isinstance(family_group, str) else family_group
	if not fg or not fg.is_active:
		return False
	if fg.head_user == user:
		return True
	return any(
		mb.user == user and mb.role == "Head" and mb.status == "Active"
		for mb in (fg.members or [])
	)


def get_head_manageable_companies(user):
	"""Return member companies where `user` is Group Head and member consented (`can_head_manage == 1`)."""
	if not user or user == "Guest" or not _group_doctype_ready():
		return []
	out = []
	for gname in get_family_groups_for_user(user=user):
		fg = frappe.get_doc("Family Group", gname)
		if not is_group_head(user, fg):
			continue
		if fg.primary_company and fg.primary_company not in out:
			out.append(fg.primary_company)
		# Track ALL companies that have ever had a member row (including Revoked).
		# A mapped company with a Revoked member (or any Active member who revoked consent)
		# must NOT become Head-manageable through the unconsented fallback.
		member_rows_by_company = {}
		for mb in fg.members or []:
			if mb.company:
				member_rows_by_company.setdefault(mb.company, []).append(mb)

		def _company_has_consent(comp):
			rows = member_rows_by_company.get(comp)
			if not rows:
				# Mapped company with no member rows defaults to allowed
				return True
			active_rows = [r for r in rows if r.status == "Active"]
			if not active_rows:
				# All member rows are Revoked/inactive -> deny Head management
				return False
			# Require consent across active member rows for that company
			return all(bool(r.can_head_manage) for r in active_rows)

		for m in fg.company_mappings or []:
			fc = m.family_company
			if not fc or fc in out:
				continue
			if not _company_has_consent(fc):
				continue
			out.append(fc)
		for comp in member_rows_by_company:
			if comp in out:
				continue
			if _company_has_consent(comp):
				out.append(comp)
	return out


def ensure_default_family_group_from_settings():
	"""Idempotently migrate the legacy `Family Accounting Settings` singleton into a `Family Group`."""
	if not _group_doctype_ready():
		return None
	settings = frappe.get_single("Family Accounting Settings")
	primary = (settings.primary_company or "").strip()
	if not primary:
		return None
	existing_name = frappe.db.get_value("Family Group", {"primary_company": primary}, "name")
	if existing_name:
		return frappe.get_doc("Family Group", existing_name)

	# Pick head_user: first Family Portal User with primary company permission, else Administrator
	head_user = None
	perm_users = frappe.get_all(
		"User Permission",
		filters={"allow": "Company", "for_value": primary},
		pluck="user",
		order_by="creation asc",
	)
	for u in perm_users:
		if u not in ("Guest",) and frappe.db.get_value("User", u, "enabled"):
			if "Family Portal User" in set(frappe.get_roles(u)):
				head_user = u
				break
	if not head_user:
		head_user = "Administrator"

	fg = frappe.new_doc("Family Group")
	fg.group_name = primary
	fg.primary_company = primary
	fg.head_user = head_user
	fg.is_active = 1
	fg.invite_enabled = 1
	fg.invite_code = secrets.token_urlsafe(12)
	fg.statement_email_account = settings.statement_email_account or None

	for m in settings.company_mappings or []:
		fg.append(
			"company_mappings",
			{
				"family_company": m.family_company,
				"primary_clearing_account": m.primary_clearing_account,
				"counterparty_clearing_account": m.counterparty_clearing_account,
				"default_expense_account": m.default_expense_account,
				"default_settlement_account": m.default_settlement_account,
				"firefly_account_name": m.firefly_account_name,
			},
		)

	for fwd in settings.statement_forwarders or []:
		fg.append("statement_forwarders", {"company": fwd.company, "email": fwd.email})

	# Attach existing enabled users holding Company User Permissions in this family
	all_cos = [primary] + [m.family_company for m in (settings.company_mappings or []) if m.family_company]
	seen_members = set()
	for comp in all_cos:
		for u in frappe.get_all("User Permission", filters={"allow": "Company", "for_value": comp}, pluck="user"):
			if not u or u == "Guest" or not frappe.db.get_value("User", u, "enabled"):
				continue
			key = (u, comp)
			if key in seen_members:
				continue
			seen_members.add(key)
			roles = set(frappe.get_roles(u))
			if u == head_user and comp == primary:
				role = "Head"
			elif "Property Manager" in roles:
				role = "Property Manager"
			elif "Family Portal User" in roles:
				role = "Member Editor"
			else:
				role = "Member Viewer"
			fg.append(
				"members",
				{
					"user": u,
					"company": comp,
					"display_name": frappe.db.get_value("User", u, "full_name") or u,
					"role": role,
					"status": "Active",
					"can_head_manage": 1,
					"joined_on": today(),
				},
			)

	fg.flags.ignore_permissions = True
	fg.insert()
	return fg
