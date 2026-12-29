# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import frappe
from frappe import _


FAMILY_VIEWER_ROLE = "Family Viewer"
FAMILY_PORTAL_USER_ROLE = "Family Portal User"
PROPERTY_MANAGER_ROLE = "Property Manager"
PROPERTY_SCOPED_DOCTYPES = (
	"Property",
	"Lease Agreement",
	"Tenant Monthly Bill",
	"TNEB Meter Reading",
)
RESTRICTED_DOCTYPES = [
	"Company",
	"Account",
	"Journal Entry",
	"GL Entry",
	"Sales Invoice",
	"Payment Entry",
	"Property",
	"Lease Agreement",
	"Tenant Monthly Bill",
	"TNEB Meter Reading",
]


def has_cross_company_property_access(user=None, company=None):
	"""Returns True if user may access Property, Lease, Billing, and TNEB records across companies
	within their Family Group (System Manager is unrestricted).
	"""
	from family_erp.setup.tenant_permissions import has_group_property_access

	return has_group_property_access(user=user, company=company)


def _configure_read_role(role_name, allow_desk=False, update_desk_access=True):
	"""
	Creates or updates a portal role with strict Read + Report permissions
	across RESTRICTED_DOCTYPES. Keeps desk_access = 0 by default so Website Users can hold it.
	"""
	if not frappe.db.exists("Role", role_name):
		role = frappe.new_doc("Role")
		role.role_name = role_name
		role.desk_access = 1 if allow_desk else 0
		role.insert(ignore_permissions=True)
		print(f"Created Role: {role_name}")
	elif update_desk_access:
		role = frappe.get_doc("Role", role_name)
		role.desk_access = 1 if allow_desk else 0
		role.flags.ignore_permissions = True
		role.save()

	props = {
		"read": 1,
		"report": 1,
		"write": 0,
		"create": 0,
		"delete": 0,
		"submit": 0,
		"cancel": 0,
		"amend": 0,
		"print": 1,
		"export": 1,
	}

	for dt in RESTRICTED_DOCTYPES:
		if not frappe.db.exists("DocType", dt):
			continue

		existing_perm = frappe.db.get_value(
			"Custom DocPerm",
			{"parent": dt, "role": role_name, "permlevel": 0},
			"name",
		)
		if not existing_perm:
			existing_standard_perm = frappe.db.get_value(
				"DocPerm",
				{"parent": dt, "role": role_name, "permlevel": 0},
				"name",
			)
			if not existing_standard_perm:
				frappe.permissions.add_permission(dt, role_name, 0)

		for ptype, val in props.items():
			try:
				frappe.permissions.update_permission_property(
					dt, role_name, 0, ptype, val, validate=False
				)
			except Exception as exc:
				frappe.logger("family_erp").warning(f"Failed to update permission property {dt}/{role_name}/{ptype}: {exc}")

	frappe.db.commit()
	print(f"Configured strict Read + Report permissions for '{role_name}' (desk_access={1 if allow_desk else 0})")


def setup_family_viewer_role(allow_desk=False):
	"""Creates or updates Role 'Family Viewer' (read-only portal viewer)."""
	_configure_read_role(FAMILY_VIEWER_ROLE, allow_desk=allow_desk)


def setup_family_portal_user_role(allow_desk=False):
	"""Creates or updates Role 'Family Portal User' (portal read + API write, desk_access=0)."""
	_configure_read_role(FAMILY_PORTAL_USER_ROLE, allow_desk=allow_desk)


def setup_property_manager_role(allow_desk=True):
	"""Creates or updates Role 'Property Manager' for cross-company Property/Rental/TNEB management."""
	if not frappe.db.exists("Role", PROPERTY_MANAGER_ROLE):
		role = frappe.new_doc("Role")
		role.role_name = PROPERTY_MANAGER_ROLE
		role.desk_access = 1 if allow_desk else 0
		role.insert(ignore_permissions=True)
		print(f"Created Role: {PROPERTY_MANAGER_ROLE}")
	else:
		role = frappe.get_doc("Role", PROPERTY_MANAGER_ROLE)
		role.desk_access = 1 if allow_desk else 0
		role.flags.ignore_permissions = True
		role.save()

	for dt in PROPERTY_SCOPED_DOCTYPES:
		if not frappe.db.exists("DocType", dt):
			continue
		is_submittable = bool(frappe.get_meta(dt).is_submittable)
		props = {
			"read": 1,
			"write": 1,
			"create": 1,
			"delete": 0,
			"report": 1,
			"print": 1,
			"export": 1,
			"email": 1,
			"submit": 1 if is_submittable else 0,
			"cancel": 1 if is_submittable else 0,
			"amend": 1 if is_submittable else 0,
		}
		existing_perm = frappe.db.get_value(
			"Custom DocPerm",
			{"parent": dt, "role": PROPERTY_MANAGER_ROLE, "permlevel": 0},
			"name",
		)
		has_any_custom_perm = bool(
			frappe.db.exists("Custom DocPerm", {"parent": dt})
		)
		existing_std_perm = frappe.db.get_value(
			"DocPerm",
			{"parent": dt, "role": PROPERTY_MANAGER_ROLE, "permlevel": 0},
			"name",
		)
		# Avoid shadowing DocType JSON perms with Custom DocPerm unless this DocType already uses them.
		if not has_any_custom_perm:
			if existing_std_perm:
				continue
			frappe.permissions.add_permission(dt, PROPERTY_MANAGER_ROLE, 0)
		elif not existing_perm:
			frappe.permissions.add_permission(dt, PROPERTY_MANAGER_ROLE, 0)
		for ptype, val in props.items():
			frappe.permissions.update_permission_property(
				dt, PROPERTY_MANAGER_ROLE, 0, ptype, val, validate=False
			)

	frappe.db.commit()
	print(
		f"Configured permissions for '{PROPERTY_MANAGER_ROLE}' on {', '.join(PROPERTY_SCOPED_DOCTYPES)}"
	)


def grant_cross_company_property_access(user_email, companies=None, role=PROPERTY_MANAGER_ROLE):
	"""
	Grants a user cross-company access ONLY to Property/Rental/TNEB doctypes via:
	1. Assigning the Property Manager role (preserving all existing roles).
	2. Adding scoped User Permission rows (allow='Company', applicable_for=<doctype>)
	   for each company where the user does not already hold a global Company permission.
	Accounting doctypes (Journal Entry, GL Entry, Account, etc.) remain locked to the
	user's global Company User Permission.
	"""
	if not frappe.db.exists("User", user_email):
		frappe.throw(_("User {0} does not exist").format(user_email))

	if role == PROPERTY_MANAGER_ROLE:
		setup_property_manager_role(allow_desk=True)

	user = frappe.get_doc("User", user_email)
	existing_roles = {r.role for r in user.roles}
	if role not in existing_roles:
		user.append("roles", {"role": role})
		user.flags.ignore_permissions = True
		user.save()

	if not companies:
		frappe.logger("family_erp").warning(
			f"grant_cross_company_property_access called for {user_email} without explicit companies; granting all companies."
		)
	target_companies = companies or frappe.get_all("Company", pluck="name", order_by="name asc")
	global_companies = set(
		frappe.get_all(
			"User Permission",
			filters={"user": user_email, "allow": "Company", "apply_to_all_doctypes": 1},
			pluck="for_value",
		)
	)

	created = 0
	for company in target_companies:
		if company in global_companies:
			continue
		if not frappe.db.exists("Company", company):
			continue
		for dt in PROPERTY_SCOPED_DOCTYPES:
			exists = frappe.db.exists(
				"User Permission",
				{
					"user": user_email,
					"allow": "Company",
					"for_value": company,
					"applicable_for": dt,
				},
			)
			if exists:
				continue
			up = frappe.new_doc("User Permission")
			up.user = user_email
			up.allow = "Company"
			up.for_value = company
			up.apply_to_all_doctypes = 0
			up.applicable_for = dt
			up.flags.ignore_permissions = True
			up.insert()
			created += 1

	frappe.clear_cache(user=user_email)
	frappe.db.commit()
	print(
		f"Granted '{role}' and {created} scoped User Permission(s) to {user_email} "
		f"across {len(target_companies)} company/companies."
	)
	return {"user": user_email, "role": role, "created_permissions": created}


def sync_property_manager_permissions_for_company(doc, method=None):
	"""Auto-grant scoped Property/Rental/TNEB User Permissions to Property Managers in the same Family Group."""
	company_name = getattr(doc, "name", None)
	if not company_name:
		return
	from family_erp.utils.family_group import get_family_group_for_company

	fg = get_family_group_for_company(company_name)
	if not fg:
		return
	group_pm_users = {
		mb.user
		for mb in (fg.members or [])
		if mb.user and mb.status == "Active" and mb.role in ("Property Manager", "Head")
	}
	if fg.head_user:
		group_pm_users.add(fg.head_user)
	pm_users = [
		u
		for u in frappe.get_all(
			"Has Role",
			filters={"role": PROPERTY_MANAGER_ROLE, "parenttype": "User"},
			pluck="parent",
		)
		if u in group_pm_users
	]
	for user_email in set(pm_users or []):
		if not user_email or user_email in ("Administrator", "Guest"):
			continue
		if not frappe.db.get_value("User", user_email, "enabled"):
			continue
		has_global = frappe.db.exists(
			"User Permission",
			{
				"user": user_email,
				"allow": "Company",
				"for_value": company_name,
				"apply_to_all_doctypes": 1,
			},
		)
		if has_global:
			continue
		for dt in PROPERTY_SCOPED_DOCTYPES:
			exists = frappe.db.exists(
				"User Permission",
				{
					"user": user_email,
					"allow": "Company",
					"for_value": company_name,
					"applicable_for": dt,
				},
			)
			if exists:
				continue
			up = frappe.new_doc("User Permission")
			up.user = user_email
			up.allow = "Company"
			up.for_value = company_name
			up.apply_to_all_doctypes = 0
			up.applicable_for = dt
			up.flags.ignore_permissions = True
			up.insert()
		frappe.clear_cache(user=user_email)


def provision_family_user(email, first_name, company, password=None, allow_desk=False, role=None):
	"""
	Creates or updates a user for portal access.
	If allow_desk is False (default): sets user_type = 'Website User' for portal-only access.
	If allow_desk is True: sets user_type = 'System User'.
	Creates User Permission locked to company with apply_to_all_doctypes=1.
	Sets password if provided.
	"""
	target_role = role or FAMILY_VIEWER_ROLE
	allowed_roles = {FAMILY_VIEWER_ROLE, FAMILY_PORTAL_USER_ROLE}
	if target_role not in allowed_roles:
		frappe.throw(
			_("Role '{0}' cannot be provisioned via provision_family_user. Allowed roles: {1}.").format(
				target_role, ", ".join(sorted(allowed_roles))
			),
			frappe.ValidationError,
		)
	_configure_read_role(target_role, allow_desk=allow_desk, update_desk_access=False)

	if not frappe.db.exists("Company", company):
		frappe.throw(_("Company {0} does not exist").format(company))

	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
		user.first_name = first_name
	else:
		user = frappe.new_doc("User")
		user.email = email
		user.first_name = first_name
		user.send_welcome_email = 0

	has_sm = any(r.role == "System Manager" for r in user.roles)
	user.user_type = "System User" if (allow_desk or has_sm) else "Website User"

	# Set portal role while preserving non-portal roles (e.g. System Manager, Property Manager)
	portal_roles = {FAMILY_VIEWER_ROLE, FAMILY_PORTAL_USER_ROLE}
	user.roles = [r for r in user.roles if r.role not in portal_roles or r.role == target_role]
	if target_role not in {r.role for r in user.roles}:
		user.append("roles", {"role": target_role})
	user.default_workspace = "Family ERP" if allow_desk else ""

	user.flags.ignore_permissions = True
	user.flags.ignore_password_policy = True
	user.save()

	if password:
		user_pass = frappe.get_doc("User", email)
		user_pass.new_password = password
		user_pass.flags.ignore_permissions = True
		user_pass.flags.ignore_password_policy = True
		user_pass.save()

	# Create User Permission for Company (scoped globally via apply_to_all_doctypes=1)
	user_perm_name = frappe.db.get_value(
		"User Permission",
		{"user": email, "allow": "Company", "for_value": company, "apply_to_all_doctypes": 1},
		"name",
	)

	if not user_perm_name:
		up = frappe.new_doc("User Permission")
		up.user = email
		up.allow = "Company"
		up.for_value = company
		up.apply_to_all_doctypes = 1
		up.applicable_for = None
		up.is_default = 1
		up.flags.ignore_permissions = True
		up.insert()
	else:
		up = frappe.get_doc("User Permission", user_perm_name)
		up.apply_to_all_doctypes = 1
		up.applicable_for = None
		up.is_default = 1
		up.flags.ignore_permissions = True
		up.save()

	# Clean up any existing global User Permissions for other companies
	other_perms = frappe.get_all(
		"User Permission",
		filters={
			"user": email,
			"allow": "Company",
			"for_value": ["!=", company],
			"apply_to_all_doctypes": 1,
		},
		pluck="name",
	)
	for p_name in other_perms:
		frappe.delete_doc("User Permission", p_name, ignore_permissions=True)

	frappe.db.commit()
	print(f"Provisioned user {email} (Role: {target_role}, Desk: {allow_desk}) locked to company {company}")
	return user
