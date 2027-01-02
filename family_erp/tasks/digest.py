# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Scheduled weekly digest email summarizing Net Worth, upcoming dues, and pending statements."""

import frappe
from frappe.utils import add_days, escape_html, flt, fmt_money
from family_erp.api.portal_common import LIQUID_ACCOUNT_NOT_CLEARING_SQL
from family_erp.utils.family_group import get_all_group_primary_companies, get_group_primary_company


def _digest_recipients(company):
	recipients = frappe.get_all(
		"Has Role",
		filters={"role": "Family Portal User", "parenttype": "User"},
		pluck="parent",
	)
	valid = []
	for u in set(recipients or []):
		if not u or "@" not in u or not frappe.db.get_value("User", u, "enabled"):
			continue
		roles = set(frappe.get_roles(u))
		has_company_perm = frappe.db.exists(
			"User Permission",
			{"user": u, "allow": "Company", "for_value": company, "apply_to_all_doctypes": 1},
		)
		if has_company_perm:
			valid.append(u)
			continue
		if "System Manager" in roles:
			any_up = frappe.db.exists(
				"User Permission",
				{"user": u, "allow": "Company", "apply_to_all_doctypes": 1},
			)
			if not any_up:
				valid.append(u)
	return sorted(valid)


def _send_weekly_digest_for_company(company):
	from family_erp.api.insights import get_net_worth_and_savings_trend, get_upcoming_due

	prev_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		nw = get_net_worth_and_savings_trend(2, company=company).get("series") or []
		due = get_upcoming_due(14, company=company).get("summary") or {}
		pending = frappe.db.sql(
			"""SELECT COUNT(*) FROM `tabStatement Staged Row` r
			   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			   WHERE l.company = %s AND r.stage_status IN ('Pending', 'Error')""",
			(company,),
		)[0][0]
		last = nw[-1] if nw else {}
		inv_html = ""
		try:
			from family_erp.api.advisory import get_home_advisories_for_company
			from family_erp.api.portfolio_perf import get_holdings_performance_for_company

			perf = get_holdings_performance_for_company(company, cache_only=True) or {}
			d1_sum = sum(flt((p or {}).get("d1_val")) for p in (perf.get("by_holding") or {}).values())
			xirrs = [
				f"{escape_html(a.replace('Investment - ', '').rsplit(' - ', 1)[0])}: {flt(info.get('xirr_pct')):+.1f}%"
				for a, info in (perf.get("account_xirr") or {}).items()
				if info and info.get("xirr_pct") is not None and not info.get("xirr_note")
			][:4]
			inv_val = sum(flt((info or {}).get("current_value")) for info in (perf.get("account_xirr") or {}).values())
			adv = get_home_advisories_for_company(company) or {}
			top_adv = [
				f"<li>[{escape_html(c.get('category') or '')}] {escape_html(c.get('title') or '')}</li>"
				for c in (adv.get("items") or [])[:4]
			]
			if inv_val > 0:
				inv_html += (
					f"<li><strong>Tracked Investments:</strong> ₹{inv_val:,.0f}"
					f" (1D: {'+' if d1_sum >= 0 else ''}₹{d1_sum:,.0f})</li>"
				)
			if xirrs:
				inv_html += f"<li><strong>Account XIRR:</strong> {' · '.join(xirrs)}</li>"
			if top_adv:
				inv_html += f"</ul><h4>Top Smart Advisory</h4><ul>{''.join(top_adv)}"
		except Exception:
			frappe.log_error(frappe.get_traceback(), f"Weekly digest investments section failed: {company}")
		body = (
			f"<h3>{escape_html(company)} — Weekly Digest</h3>"
			f"<ul>"
			f"<li><strong>Net Worth:</strong> ₹{flt(last.get('net_worth', 0)):,.2f}</li>"
			f"<li><strong>This Month:</strong> Income ₹{flt(last.get('income', 0)):,.2f} · Expense ₹{flt(last.get('expense', 0)):,.2f} ({flt(last.get('savings_rate', 0)):.1f}% savings rate)</li>"
			f"<li><strong>Upcoming Due (14d):</strong> {int(due.get('total', 0) or 0)} item(s) ({int(due.get('overdue', 0) or 0)} overdue)</li>"
			f"<li><strong>Pending Statement Rows:</strong> {int(pending or 0)}</li>"
			f"{inv_html}"
			f"</ul>"
		)
		valid = _digest_recipients(company)
		if not valid:
			return {"ok": False, "company": company, "reason": "No enabled recipients."}
		sent = []
		for rcpt in valid:
			try:
				frappe.sendmail(recipients=[rcpt], subject=f"{company} Weekly Finance Digest", message=body)
				sent.append(rcpt)
			except Exception:
				frappe.log_error(frappe.get_traceback(), f"Weekly digest send failed for {rcpt}")
		return {"ok": bool(sent), "company": company, "recipients": sent}
	finally:
		frappe.set_user(prev_user)


def send_weekly_digest(company=None):
	"""Send a concise weekly financial digest to enabled System Managers / Family Portal Users."""
	if not frappe.db.exists("Email Account", {"default_outgoing": 1, "enable_outgoing": 1}):
		return {"ok": False, "reason": "No default outgoing Email Account configured."}

	companies = [company] if company else get_all_group_primary_companies()
	if not companies:
		return {"ok": False, "reason": "No primary company configured."}

	if len(companies) == 1:
		res = _send_weekly_digest_for_company(companies[0])
		res.pop("company", None)
		return res

	results = [_send_weekly_digest_for_company(c) for c in companies]
	all_recipients = sorted({r for res in results for r in (res.get("recipients") or [])})
	return {"ok": any(r.get("ok") for r in results), "recipients": all_recipients, "results": results}


def build_monthly_snapshot_html(company=None):
	"""Build a crisp HTML Monthly Household Snapshot covering Net Worth, Cash, Savings Rate, Top 5 Categories, Unpaid Rent, CC Dues & TNEB spikes."""
	if not company:
		company = get_group_primary_company()
	if not company:
		return {"subject": "Monthly Snapshot", "html": "<p>No primary company configured.</p>"}

	from family_erp.api.insights import get_net_worth_and_savings_trend, get_upcoming_due
	from family_erp.api.planning import get_credit_card_cycles
	from family_erp.api.tools import get_tneb_anomalies
	from frappe.utils import add_months, getdate, today

	prev_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		t = getdate(today())
		cur_m_start = t.replace(day=1)
		prev_m_end = add_days(cur_m_start, -1)
		prev_m_start = prev_m_end.replace(day=1)
		m_start = str(prev_m_start)
		m_end = str(prev_m_end)
		nw_series = get_net_worth_and_savings_trend(3, company=company).get("series") or []
		prev_m_key = prev_m_start.strftime("%Y-%m")
		matched_idx = next(
			(i for i, row in enumerate(nw_series) if str(row.get("month") or "") == prev_m_key),
			None,
		)
		if matched_idx is not None:
			last = nw_series[matched_idx]
			prev_m = nw_series[matched_idx - 1] if matched_idx >= 1 else {}
		else:
			last = nw_series[-2] if len(nw_series) >= 2 else (nw_series[-1] if nw_series else {})
			prev_m = nw_series[-3] if len(nw_series) >= 3 else {}
		nw_cur = flt(last.get("net_worth", 0))
		nw_delta = nw_cur - flt(prev_m.get("net_worth", nw_cur))

		liq = flt(
			frappe.db.sql(
				f"""SELECT COALESCE(SUM(gle.debit - gle.credit), 0)
				   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
				   WHERE gle.company = %s AND gle.is_cancelled = 0
				     AND acc.account_type IN ('Bank', 'Cash') AND acc.is_group = 0
				     AND {LIQUID_ACCOUNT_NOT_CLEARING_SQL}""",
				(company,),
			)[0][0]
		)

		top_cats = frappe.db.sql(
			"""SELECT acc.account_name, ROUND(SUM(gle.debit - gle.credit), 2) AS amt
			   FROM `tabGL Entry` gle INNER JOIN `tabAccount` acc ON acc.name = gle.account
			   WHERE gle.company = %s AND gle.is_cancelled = 0 AND acc.root_type = 'Expense'
			     AND gle.posting_date BETWEEN %s AND %s
			   GROUP BY acc.account_name
			   ORDER BY amt DESC LIMIT 5""",
			(company, m_start, m_end),
			as_dict=True,
		)

		cc_info = get_credit_card_cycles(company=company) or {}
		due_info = get_upcoming_due(30, company=company).get("summary") or {}
		unpaid_rent = flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(si.outstanding_amount), 0)
				   FROM `tabTenant Monthly Bill` tmb
				   INNER JOIN `tabSales Invoice` si ON si.name = tmb.sales_invoice
				   WHERE tmb.docstatus = 1 AND si.docstatus = 1 AND si.company = %s AND si.outstanding_amount > 0""",
				(company,),
			)[0][0]
		)
		spikes = (get_tneb_anomalies(company=company).get("anomalies") or [])[:5]

		month_lbl = prev_m_end.strftime("%B %Y")
		cats_li = "".join(
			f"<li>{escape_html(c.account_name or '')}: <strong>₹{flt(c.amt):,.2f}</strong></li>" for c in top_cats
		) or f"<li>No expenses recorded in {escape_html(month_lbl)}</li>"
		spike_li = "".join(
			f"<li>{escape_html(s.get('property') or '')}: {s.get('units')}u vs avg {s.get('avg_units')}u (+{s.get('spike_pct')}%)</li>"
			for s in spikes
		) or "<li>None</li>"

		subject = f"{company} — Monthly Household Snapshot ({month_lbl})"
		html = f"""
		<div style="font-family:system-ui,-apple-system,sans-serif;color:#1e293b;max-width:620px;line-height:1.45;">
			<h2 style="margin:0 0 8px;color:#1e3a8a;">{escape_html(company)} — {escape_html(month_lbl)} Snapshot</h2>
			<table style="width:100%;border-collapse:collapse;margin:10px 0;">
				<tr>
					<td style="padding:8px;border:1px solid #e2e8f0;background:#f8fafc;"><strong>Net Worth</strong><br><span style="font-size:16px;">₹{nw_cur:,.2f}</span><br><small style="color:{'#059669' if nw_delta >= 0 else '#dc2626'};">{'+' if nw_delta >= 0 else ''}₹{nw_delta:,.2f} vs prev mo</small></td>
					<td style="padding:8px;border:1px solid #e2e8f0;background:#f8fafc;"><strong>Liquid Cash</strong><br><span style="font-size:16px;">₹{liq:,.2f}</span><br><small>Savings rate: {last.get('savings_rate', 0)}%</small></td>
					<td style="padding:8px;border:1px solid #e2e8f0;background:#f8fafc;"><strong>Credit Card Dues</strong><br><span style="font-size:16px;color:#dc2626;">₹{flt(cc_info.get('total_owed', 0)):,.2f}</span><br><small>Unpaid Rent: ₹{unpaid_rent:,.2f}</small></td>
				</tr>
			</table>
			<h4 style="margin:12px 0 4px;">Top 5 Expense Categories ({escape_html(month_lbl)})</h4>
			<ul style="margin:0 0 10px 18px;">{cats_li}</ul>
			<h4 style="margin:12px 0 4px;">Upcoming Bills (Next 30d)</h4>
			<p style="margin:0 0 10px;">{due_info.get('total', 0)} item(s) due ({due_info.get('overdue', 0)} overdue)</p>
			<h4 style="margin:12px 0 4px;">TNEB Usage Spikes</h4>
			<ul style="margin:0 0 10px 18px;">{spike_li}</ul>
		</div>"""
		return {"subject": subject, "html": html}
	finally:
		frappe.set_user(prev_user)


def _send_monthly_snapshot_for_company(company):
	valid = _digest_recipients(company) if company else []
	if not valid:
		return {"ok": False, "company": company, "reason": "No enabled recipients."}
	snap = build_monthly_snapshot_html(company)
	sent = []
	for rcpt in valid:
		try:
			frappe.sendmail(recipients=[rcpt], subject=snap["subject"], message=snap["html"])
			sent.append(rcpt)
		except Exception:
			frappe.log_error(title=f"Monthly snapshot email failed ({company} -> {rcpt})", message=frappe.get_traceback())
	return {"ok": bool(sent), "company": company, "recipients": sent, "subject": snap["subject"]}


def send_monthly_snapshot(company=None):
	"""Send the Monthly Household Snapshot email to enabled Family Portal Users authorized for company."""
	if not frappe.db.exists("Email Account", {"default_outgoing": 1, "enable_outgoing": 1}):
		return {"ok": False, "reason": "No default outgoing Email Account configured."}
	companies = [company] if company else get_all_group_primary_companies()
	if not companies:
		return {"ok": False, "reason": "No primary company configured."}
	if len(companies) == 1:
		res = _send_monthly_snapshot_for_company(companies[0])
		res.pop("company", None)
		return res
	results = [_send_monthly_snapshot_for_company(c) for c in companies]
	all_recipients = sorted({r for res in results for r in (res.get("recipients") or [])})
	return {"ok": any(r.get("ok") for r in results), "recipients": all_recipients, "results": results}
