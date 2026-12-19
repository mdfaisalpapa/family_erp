# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Scheduled weekly digest email summarizing Net Worth, upcoming dues, and pending statements."""

import frappe
from frappe.utils import flt, fmt_money


def send_weekly_digest():
	"""Send a concise weekly financial digest to enabled System Managers / Family Portal Users."""
	if not frappe.db.exists("Email Account", {"default_outgoing": 1, "enable_outgoing": 1}):
		return {"ok": False, "reason": "No default outgoing Email Account configured."}

	settings = frappe.get_single("Family Accounting Settings")
	company = settings.primary_company
	if not company:
		return {"ok": False, "reason": "No primary company configured."}

	from family_erp.api.insights import get_net_worth_and_savings_trend, get_upcoming_due

	prev_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		nw = get_net_worth_and_savings_trend(2).get("series") or []
		due = get_upcoming_due(14).get("summary") or {}
		pending = frappe.db.sql(
			"""SELECT COUNT(*) FROM `tabStatement Staged Row` r
			   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			   WHERE l.company = %s AND r.stage_status IN ('Pending', 'Error')""",
			(company,),
		)[0][0]
		last = nw[-1] if nw else {}
		body = (
			f"<h3>{company} — Weekly Digest</h3>"
			f"<ul>"
			f"<li><strong>Net Worth:</strong> ₹{flt(last.get('net_worth', 0)):,.2f}</li>"
			f"<li><strong>This Month:</strong> Income ₹{flt(last.get('income', 0)):,.2f} · Expense ₹{flt(last.get('expense', 0)):,.2f} ({last.get('savings_rate', 0)}% savings rate)</li>"
			f"<li><strong>Upcoming Due (14d):</strong> {due.get('total', 0)} item(s) ({due.get('overdue', 0)} overdue)</li>"
			f"<li><strong>Pending Statement Rows:</strong> {pending}</li>"
			f"</ul>"
		)
		recipients = frappe.get_all(
			"Has Role",
			filters={"role": "Family Portal User", "parenttype": "User"},
			pluck="parent",
		)
		valid = [
			u for u in set(recipients or [])
			if u and "@" in u and frappe.db.get_value("User", u, "enabled")
		]
		if not valid:
			return {"ok": False, "reason": "No enabled recipients."}
		frappe.sendmail(recipients=valid, subject=f"{company} Weekly Finance Digest", message=body)
		return {"ok": True, "recipients": valid}
	finally:
		frappe.set_user(prev_user)
