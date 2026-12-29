# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Whitelisted SaaS Family Group APIs:
- View current user's Family Group, members, consent status & invite code (Head only)
- Create a new Family Group (with Head company)
- Join an existing Family Group via invite code (auto-provisions clearing accounts & mapping)
- Rotate invite code, toggle member consent (`can_head_manage`), and revoke members
"""

import secrets

import frappe
from frappe import _
from frappe.utils import cint, today

from family_erp.utils.family_group import (
	get_family_group_for_company,
	get_family_group_for_user,
	get_head_manageable_companies,
	is_group_head,
)


def _ensure_clearing_account(company, account_name, root_type, account_type=""):
	abbr = frappe.get_cached_value("Company", company, "abbr")
	full_name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", full_name):
		return full_name
	parent = frappe.db.get_value(
		"Account",
		{"company": company, "is_group": 1, "root_type": root_type, "parent_account": ("not in", ("", None))},
		"name",
		order_by="lft asc",
	) or frappe.db.get_value(
		"Account",
		{"company": company, "is_group": 1, "root_type": root_type},
		"name",
	)
	acc = frappe.new_doc("Account")
	acc.account_name = account_name
	acc.company = company
	acc.parent_account = parent
	acc.is_group = 0
	acc.root_type = root_type
	if account_type:
		acc.account_type = account_type
	acc.flags.ignore_permissions = True
	acc.insert()
	return acc.name


def _ensure_company(company_name, default_currency="INR"):
	clean = str(company_name or "").strip()
	if not clean:
		frappe.throw(_("Company name is required."))
	if frappe.db.exists("Company", clean):
		return clean
	words = [w for w in clean.split() if w]
	base_abbr = ("".join(w[0] for w in words)[:4] or clean[:3]).upper()
	abbr = base_abbr
	idx = 1
	while frappe.db.exists("Company", {"abbr": abbr}):
		idx += 1
		abbr = f"{base_abbr}{idx}"
	co = frappe.new_doc("Company")
	co.company_name = clean
	co.abbr = abbr
	co.default_currency = default_currency
	co.country = "India"
	co.flags.ignore_permissions = True
	co.insert()
	return co.name


def _grant_company_user_perm(user, company, role_name="Family Portal User"):
	if role_name and not frappe.db.exists("Has Role", {"parent": user, "role": role_name}):
		if frappe.db.exists("Role", role_name):
			u = frappe.get_doc("User", user)
			u.append("roles", {"role": role_name})
			u.flags.ignore_permissions = True
			u.save()
	if not frappe.db.exists("User Permission", {"user": user, "allow": "Company", "for_value": company}):
		up = frappe.new_doc("User Permission")
		up.user = user
		up.allow = "Company"
		up.for_value = company
		up.apply_to_all_doctypes = 1
		up.flags.ignore_permissions = True
		up.insert()


def _serialize_group(fg, user):
	head = is_group_head(user, fg)
	return {
		"name": fg.name,
		"group_name": fg.group_name,
		"slug": fg.slug,
		"primary_company": fg.primary_company,
		"head_user": fg.head_user,
		"is_head": head,
		"invite_enabled": cint(fg.invite_enabled),
		"invite_code": fg.invite_code if head else "",
		"members": [
			{
				"user": mb.user,
				"company": mb.company,
				"display_name": mb.display_name,
				"role": mb.role,
				"status": mb.status,
				"can_head_manage": cint(mb.can_head_manage),
				"joined_on": str(mb.joined_on or ""),
			}
			for mb in (fg.members or [])
		],
		"company_mappings": [
			{
				"family_company": m.family_company,
				"primary_clearing_account": m.primary_clearing_account,
				"counterparty_clearing_account": m.counterparty_clearing_account,
			}
			for m in (fg.company_mappings or [])
		],
		"manageable_companies": get_head_manageable_companies(user) if head else [],
	}


@frappe.whitelist()
def get_my_family_group():
	"""Return the authenticated user's active Family Group (invite_code visible to Head only)."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	fg = get_family_group_for_user(user=user)
	if not fg:
		return {"ok": True, "group": None}
	return {"ok": True, "group": _serialize_group(fg, user)}


@frappe.whitelist()
def get_group_manageable_companies():
	"""Return companies the current Group Head may manage (respecting member consent)."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	return {"ok": True, "companies": get_head_manageable_companies(user)}


@frappe.whitelist(methods=["POST"])
def create_family_group(group_name, head_company_name=None, default_currency="INR"):
	"""Create a new Family Group with the caller as Head (SaaS self-service onboarding)."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	gname = str(group_name or "").strip()
	if not gname:
		frappe.throw(_("Group name is required."))
	if frappe.db.exists("Family Group", gname):
		frappe.throw(_("A Family Group named '{0}' already exists.").format(gname))

	existing_co = frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": "Company", "apply_to_all_doctypes": 1},
		pluck="for_value",
		limit=1,
	)
	if head_company_name:
		req_co = str(head_company_name).strip()
		if frappe.db.exists("Company", req_co) and req_co not in existing_co and "System Manager" not in set(frappe.get_roles(user)):
			frappe.throw(_("Company '{0}' already exists. Choose a unique name.").format(req_co), frappe.PermissionError)
		primary_company = _ensure_company(req_co, default_currency=default_currency)
	elif existing_co:
		primary_company = existing_co[0]
	else:
		primary_company = _ensure_company(gname, default_currency=default_currency)

	if get_family_group_for_company(primary_company):
		frappe.throw(_("Company '{0}' already belongs to an active Family Group.").format(primary_company))

	_grant_company_user_perm(user, primary_company, role_name="Family Portal User")

	fg = frappe.new_doc("Family Group")
	fg.group_name = gname
	fg.primary_company = primary_company
	fg.head_user = user
	fg.is_active = 1
	fg.invite_enabled = 1
	fg.invite_code = secrets.token_urlsafe(12)
	fg.flags.ignore_permissions = True
	fg.insert()
	return {"ok": True, "group": _serialize_group(fg, user)}


@frappe.whitelist(methods=["POST"])
def join_family_group(invite_code, member_company_name=None, can_head_manage=1):
	"""Join an existing Family Group using a valid invite code (auto-creates clearing accounts)."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Authentication required."), frappe.PermissionError)
	code = str(invite_code or "").strip()
	if not code:
		frappe.throw(_("Invite code is required."))
	gname = frappe.db.get_value(
		"Family Group",
		{"invite_code": code, "invite_enabled": 1, "is_active": 1},
		"name",
	)
	if not gname:
		frappe.throw(_("Invalid or disabled invite code."), frappe.PermissionError)

	fg = frappe.get_doc("Family Group", gname)
	existing_member = next((mb for mb in (fg.members or []) if mb.user == user and mb.status == "Active"), None)
	if existing_member:
		return {"ok": True, "already_member": True, "group": _serialize_group(fg, user)}

	user_cos = frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": "Company", "apply_to_all_doctypes": 1},
		pluck="for_value",
		limit=1,
	)
	if member_company_name:
		req_co = str(member_company_name).strip()
		if frappe.db.exists("Company", req_co) and req_co not in user_cos and "System Manager" not in set(frappe.get_roles(user)):
			frappe.throw(_("Company '{0}' already exists. Choose a unique name.").format(req_co), frappe.PermissionError)
		member_co = _ensure_company(req_co)
	elif user_cos:
		member_co = user_cos[0]
	else:
		full_name = frappe.db.get_value("User", user, "full_name") or user.split("@")[0]
		member_co = _ensure_company(f"{full_name} ({fg.slug[:8]})")

	if member_co == fg.primary_company:
		frappe.throw(_("Cannot join as member using the Head company."))

	_grant_company_user_perm(user, member_co, role_name="Family Portal User")

	# Auto-create paired inter-company clearing accounts & mapping if not already mapped
	if not any(m.family_company == member_co for m in (fg.company_mappings or [])):
		p_clr = _ensure_clearing_account(fg.primary_company, f"Due from {member_co}", "Asset")
		c_clr = _ensure_clearing_account(member_co, f"Due to {fg.primary_company}", "Liability")
		fg.append(
			"company_mappings",
			{
				"family_company": member_co,
				"primary_clearing_account": p_clr,
				"counterparty_clearing_account": c_clr,
			},
		)

	fg.append(
		"members",
		{
			"user": user,
			"company": member_co,
			"display_name": frappe.db.get_value("User", user, "full_name") or user,
			"role": "Member Editor",
			"status": "Active",
			"can_head_manage": 1 if cint(can_head_manage) else 0,
			"joined_on": today(),
		},
	)
	fg.flags.ignore_permissions = True
	fg.save()
	return {"ok": True, "group": _serialize_group(fg, user)}


@frappe.whitelist(methods=["POST"])
def regenerate_group_invite_code(invite_enabled=1):
	user = frappe.session.user
	fg = get_family_group_for_user(user=user)
	if not fg or not is_group_head(user, fg):
		frappe.throw(_("Only the Group Head can manage invite codes."), frappe.PermissionError)
	fg.invite_code = secrets.token_urlsafe(12)
	fg.invite_enabled = 1 if cint(invite_enabled) else 0
	fg.flags.ignore_permissions = True
	fg.save()
	return {"ok": True, "invite_code": fg.invite_code, "invite_enabled": cint(fg.invite_enabled)}


@frappe.whitelist(methods=["POST"])
def set_member_consent(can_head_manage, member_user=None):
	"""Allow a member (or Head for revoking self-unmanaged) to toggle `can_head_manage` delegation."""
	user = frappe.session.user
	fg = get_family_group_for_user(user=user)
	if not fg:
		frappe.throw(_("You do not belong to an active Family Group."), frappe.PermissionError)
	target_user = str(member_user or user).strip()
	if target_user != user and not is_group_head(user, fg):
		frappe.throw(_("You can only change your own delegation consent."), frappe.PermissionError)
	row = next((mb for mb in (fg.members or []) if mb.user == target_user and mb.status == "Active"), None)
	if not row:
		frappe.throw(_("Active member not found in group."))
	if row.role == "Head" and not cint(can_head_manage):
		frappe.throw(_("The Group Head always retains management access to the primary company."))
	row.can_head_manage = 1 if cint(can_head_manage) else 0
	fg.flags.ignore_permissions = True
	fg.save()
	return {"ok": True, "member_user": target_user, "can_head_manage": cint(row.can_head_manage)}


@frappe.whitelist(methods=["POST"])
def remove_group_member(member_user):
	"""Revoke a member's access from the Family Group without deleting any accounting records."""
	user = frappe.session.user
	fg = get_family_group_for_user(user=user)
	if not fg or not is_group_head(user, fg):
		frappe.throw(_("Only the Group Head can remove members."), frappe.PermissionError)
	target = str(member_user or "").strip()
	row = next((mb for mb in (fg.members or []) if mb.user == target and mb.status == "Active"), None)
	if not row:
		frappe.throw(_("Active member not found."))
	if row.role == "Head":
		frappe.throw(_("Cannot remove the Group Head."))
	row.status = "Revoked"
	row.can_head_manage = 0
	fg.flags.ignore_permissions = True
	fg.save()
	return {"ok": True, "revoked_user": target}
