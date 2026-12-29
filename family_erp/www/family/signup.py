# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Self-service Family Group onboarding wizard at `/family/signup`."""

import frappe
from frappe import _

no_cache = 1


def get_context(context):
	context["no_cache"] = 1
	context["title"] = _("Family ERP — Group Onboarding")
	invite = (frappe.form_dict.get("invite") or "").strip()
	context["invite_code"] = invite

	user = frappe.session.user
	context["is_logged_in"] = bool(user and user != "Guest")
	context["user"] = user if context["is_logged_in"] else ""
	context["user_name"] = frappe.utils.get_fullname(user) if context["is_logged_in"] else ""
	context["csrf_token"] = (
		frappe.sessions.get_csrf_token()
		if context["is_logged_in"] and getattr(frappe.local, "session_obj", None)
		else ""
	)

	context["invite_group_name"] = ""
	if invite and frappe.db.table_exists("Family Group"):
		gname = frappe.db.get_value(
			"Family Group",
			{"invite_code": invite, "invite_enabled": 1, "is_active": 1},
			"group_name",
		)
		context["invite_group_name"] = gname or ""

	context["existing_group"] = ""
	if context["is_logged_in"]:
		from family_erp.utils.family_group import get_family_group_for_user

		fg = get_family_group_for_user(user=user)
		context["existing_group"] = fg.group_name if fg else ""
