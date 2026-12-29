# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Lightweight ledger-change broadcast helpers (Redis version token + Socket.IO realtime)."""

import time
import frappe


def _version_cache_key(company):
	return f"family_ledger_version::{company}"


def get_ledger_version_token(company):
	"""Return current monotonic change token for `company` from cache."""
	if not company:
		return "0"
	try:
		val = frappe.cache.get_value(_version_cache_key(company))
		return str(val or "0")
	except Exception:
		return "0"


def bump_ledger_version(company, doctype="", docname=""):
	"""Bump cache version token and emit Frappe realtime event after commit."""
	if not company:
		return
	token = f"{int(time.time() * 1000)}"
	payload = {
		"company": company,
		"version": token,
		"doctype": doctype or "",
		"name": docname or "",
	}
	try:
		frappe.cache.set_value(_version_cache_key(company), token)
	except Exception:
		pass
	try:
		target_users = set(
			frappe.get_all(
				"User Permission",
				filters={"allow": "Company", "for_value": company, "apply_to_all_doctypes": 1},
				pluck="user",
				ignore_permissions=True,
			)
		)
		try:
			from family_erp.utils.family_group import get_family_group_for_company

			fg = get_family_group_for_company(company)
			if fg and fg.head_user:
				target_users.add(fg.head_user)
		except Exception:
			pass
		for u in target_users:
			if u and u != "Guest":
				frappe.publish_realtime(
					event="family_ledger_updated",
					message=payload,
					user=u,
					after_commit=True,
				)
	except Exception:
		pass


def on_ledger_doc_change(doc, method=None):
	"""doc_events handler for Journal Entry, Family Transaction, and Quick Expense submit/cancel."""
	try:
		doctype = getattr(doc, "doctype", "") or ""
		docname = getattr(doc, "name", "") or ""
		companies = set()
		for field in ("company", "primary_company", "family_company"):
			val = (getattr(doc, field, None) or "").strip()
			if val:
				companies.add(val)
		for comp in companies:
			bump_ledger_version(comp, doctype=doctype, docname=docname)
	except Exception:
		# Never block accounting submit/cancel due to realtime notification failure
		pass
