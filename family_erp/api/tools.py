# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Utility APIs: CSV exports, FY tax summary, family dues summary, duplicate JE scanner, TNEB anomalies, and manual statement upload."""

import base64
import csv
import hashlib
import io

import frappe
from frappe import _
from frappe.utils import add_days, flt, getdate, now_datetime, today

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company
from family_erp.setup.permissions import has_cross_company_property_access


def _csv_response(filename, headers, rows):
	buf = io.StringIO()
	writer = csv.writer(buf)
	writer.writerow(headers)
	for r in rows:
		writer.writerow(r)
	frappe.local.response.filename = filename
	frappe.local.response.filecontent = buf.getvalue().encode("utf-8-sig")
	frappe.local.response.type = "download"


@frappe.whitelist()
def export_transactions_csv(from_date=None, to_date=None, tx_type=None, search=None):
	"""Download filtered Journal Entry lines for the user's locked company as CSV."""
	company, _can_write = _resolve_portal_company()
	where = ["je.company = %s", "je.docstatus = 1"]
	params = [company]
	if from_date:
		where.append("je.posting_date >= %s")
		params.append(str(from_date))
	if to_date:
		where.append("je.posting_date <= %s")
		params.append(str(to_date))
	if search and str(search).strip():
		like = f"%{str(search).strip()}%"
		where.append("(COALESCE(je.user_remark, '') LIKE %s OR je.name LIKE %s)")
		params.extend([like, like])

	rows = frappe.db.sql(
		f"""SELECT je.posting_date, je.name, je.voucher_type, je.cheque_no,
		           jea.account, jea.debit_in_account_currency, jea.credit_in_account_currency,
		           je.user_remark
		    FROM `tabJournal Entry` je
		    INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		    WHERE {' AND '.join(where)}
		    ORDER BY je.posting_date DESC, je.name DESC
		    LIMIT 10000""",
		tuple(params),
		as_list=True,
	)
	_csv_response(
		f"transactions_{company.replace(' ', '_')}_{today()}.csv",
		["Date", "Voucher", "Type", "Ref/Cheque", "Account", "Debit", "Credit", "Description"],
		rows,
	)


@frappe.whitelist()
def export_account_statement_csv(account, from_date=None, to_date=None):
	"""Download GL statement for a single Account inside the user's locked company."""
	company, _can_write = _resolve_portal_company()
	acc_company = frappe.db.get_value("Account", account, "company")
	if not acc_company or acc_company != company:
		frappe.throw(_("Account does not belong to your company."), frappe.PermissionError)

	where = ["company = %s", "account = %s", "is_cancelled = 0"]
	params = [company, account]
	if from_date:
		where.append("posting_date >= %s")
		params.append(str(from_date))
	if to_date:
		where.append("posting_date <= %s")
		params.append(str(to_date))

	rows = frappe.db.sql(
		f"""SELECT posting_date, voucher_type, voucher_no, against, debit, credit, remarks
		    FROM `tabGL Entry`
		    WHERE {' AND '.join(where)}
		    ORDER BY posting_date ASC, creation ASC
		    LIMIT 10000""",
		tuple(params),
		as_list=True,
	)
	safe_acc = "".join(c if c.isalnum() else "_" for c in account)[:40]
	_csv_response(
		f"statement_{safe_acc}_{today()}.csv",
		["Date", "Voucher Type", "Voucher No", "Against", "Debit", "Credit", "Remarks"],
		rows,
	)


@frappe.whitelist()
def export_tneb_csv(owner_company=None):
	"""Download TNEB Meter Readings scoped by role & User Permissions."""
	portal_company, _can_write = _resolve_portal_company()
	filters = {}
	if has_cross_company_property_access():
		if owner_company:
			c_list = [c.strip() for c in str(owner_company).split(",") if c.strip()]
			if len(c_list) == 1:
				filters["owner_company"] = c_list[0]
			elif c_list:
				filters["owner_company"] = ["in", c_list]
	elif portal_company:
		filters["owner_company"] = portal_company

	rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=[
			"assessment_date", "due_date", "owner_company", "property", "meter_label",
			"service_no", "consumer_name", "kwh_reading", "units_consumed",
			"amount_to_be_paid", "amount_paid", "payment_status", "receipt_no",
		],
		order_by="assessment_date desc, service_no asc",
		limit_page_length=5000,
	)
	out = [
		[
			r.assessment_date, r.due_date, r.owner_company, r.property, r.meter_label,
			r.service_no, r.consumer_name, r.kwh_reading, r.units_consumed,
			r.amount_to_be_paid, r.amount_paid, r.payment_status, r.receipt_no,
		]
		for r in rows
	]
	_csv_response(
		f"tneb_readings_{today()}.csv",
		["Assessment Date", "Due Date", "Owner", "Property", "Meter", "Service No", "Consumer", "KWH", "Units", "Bill Amount", "Paid", "Status", "Receipt"],
		out,
	)


@frappe.whitelist()
def export_rent_bills_csv(owner_company=None):
	"""Download Tenant Monthly Bills scoped by role & User Permissions."""
	portal_company, _can_write = _resolve_portal_company()
	filters = {}
	if has_cross_company_property_access():
		if owner_company:
			c_list = [c.strip() for c in str(owner_company).split(",") if c.strip()]
			if len(c_list) == 1:
				filters["owner_company"] = c_list[0]
			elif c_list:
				filters["owner_company"] = ["in", c_list]
	elif portal_company:
		filters["owner_company"] = portal_company

	rows = frappe.get_list(
		"Tenant Monthly Bill",
		filters=filters,
		fields=[
			"billing_month", "posting_date", "owner_company", "property", "tenant",
			"rent_amount", "eb_units", "eb_amount", "water_amount", "other_charges",
			"total_amount", "sales_invoice", "docstatus",
		],
		order_by="billing_month desc, posting_date desc",
		limit_page_length=5000,
	)
	status_lbl = {0: "Draft", 1: "Submitted", 2: "Cancelled"}
	out = [
		[
			r.billing_month, r.posting_date, r.owner_company, r.property, r.tenant,
			r.rent_amount, r.eb_units, r.eb_amount, r.water_amount, r.other_charges,
			r.total_amount, r.sales_invoice, status_lbl.get(r.docstatus, str(r.docstatus)),
		]
		for r in rows
	]
	_csv_response(
		f"rent_bills_{today()}.csv",
		["Month", "Posting Date", "Owner", "Property", "Tenant", "Rent", "EB Units", "EB Amount", "Water", "Other", "Total", "Sales Invoice", "Status"],
		out,
	)


@frappe.whitelist()
def get_fy_tax_summary(fy_start_year=None):
	"""Aggregate Indian FY (Apr–Mar) income, expenses, and tax-relevant tag totals."""
	company, _can_write = _resolve_portal_company()
	t_dt = getdate(today())
	default_fy = t_dt.year if t_dt.month >= 4 else t_dt.year - 1
	fy = int(fy_start_year or default_fy)
	s_date = f"{fy}-04-01"
	e_date = f"{fy + 1}-03-31"

	cat_rows = frappe.db.sql(
		"""SELECT a.root_type, a.account_name, gle.account,
		          COALESCE(SUM(gle.debit - gle.credit), 0) AS net_dr
		   FROM `tabGL Entry` gle
		   INNER JOIN `tabAccount` a ON a.name = gle.account
		   WHERE gle.company = %s AND gle.is_cancelled = 0
		     AND a.root_type IN ('Income', 'Expense') AND a.is_group = 0
		     AND gle.posting_date BETWEEN %s AND %s
		   GROUP BY a.root_type, a.account_name, gle.account
		   ORDER BY a.root_type ASC, ABS(COALESCE(SUM(gle.debit - gle.credit), 0)) DESC""",
		(company, s_date, e_date),
		as_dict=True,
	)

	tag_rows = frappe.db.sql(
		"""SELECT tl.tag, COUNT(DISTINCT je.name) AS tx_count, COALESCE(SUM(je.total_debit), 0) AS total_amount
		   FROM `tabTag Link` tl
		   INNER JOIN `tabJournal Entry` je ON je.name = tl.document_name
		   WHERE tl.document_type = 'Journal Entry'
		     AND je.company = %s AND je.docstatus = 1
		     AND je.posting_date BETWEEN %s AND %s
		   GROUP BY tl.tag
		   ORDER BY total_amount DESC""",
		(company, s_date, e_date),
		as_dict=True,
	)

	income_items = [
		{"account": r.account, "account_name": r.account_name, "amount": round(-flt(r.net_dr), 2)}
		for r in cat_rows
		if r.root_type == "Income" and flt(r.net_dr) < 0
	]
	expense_items = [
		{"account": r.account, "account_name": r.account_name, "amount": round(flt(r.net_dr), 2)}
		for r in cat_rows
		if r.root_type == "Expense" and flt(r.net_dr) > 0
	]
	total_inc = round(sum(i["amount"] for i in income_items), 2)
	total_exp = round(sum(e["amount"] for e in expense_items), 2)
	return {
		"ok": True,
		"company": company,
		"fy_label": f"FY {fy}-{str(fy + 1)[-2:]}",
		"from_date": s_date,
		"to_date": e_date,
		"total_income": total_inc,
		"total_expense": total_exp,
		"net_surplus": round(total_inc - total_exp, 2),
		"income": income_items[:15],
		"expense": expense_items[:20],
		"tags": [
			{"tag": r.tag, "tx_count": int(r.tx_count or 0), "amount": round(flt(r.total_amount or 0), 2)}
			for r in tag_rows
		],
	}


@frappe.whitelist()
def get_family_dues_summary():
	"""Return live inter-family clearing account balances for one-click settlement."""
	company, can_write = _resolve_portal_company()
	settings = frappe.get_single("Family Accounting Settings")
	out = []
	for m in (settings.company_mappings or []):
		acct = (m.primary_clearing_account or "").strip()
		if not acct or not frappe.db.exists("Account", acct):
			continue
		if frappe.db.get_value("Account", acct, "company") != company:
			continue
		bal = frappe.db.sql(
			"""SELECT COALESCE(SUM(debit - credit), 0)
			   FROM `tabGL Entry`
			   WHERE company = %s AND account = %s AND is_cancelled = 0""",
			(company, acct),
		)[0][0]
		bal = round(flt(bal or 0), 2)
		out.append(
			{
				"family_company": m.family_company,
				"clearing_account": acct,
				"balance": bal,
				"direction": "They owe you" if bal > 0 else ("You owe them" if bal < 0 else "Settled"),
			}
		)
	return {"ok": True, "company": company, "can_write": can_write, "dues": out}


@frappe.whitelist()
def scan_duplicate_journal_entries(days=90):
	"""Detect possible duplicate submitted Journal Entries (same account, side, amount within +/- 1 day)."""
	company, can_write = _resolve_portal_company()
	since = add_days(today(), -max(7, min(int(days or 90), 365)))

	rows = frappe.db.sql(
		"""SELECT je.name, je.posting_date, je.user_remark, jea.account,
		          jea.debit_in_account_currency AS dr, jea.credit_in_account_currency AS cr
		   FROM `tabJournal Entry` je
		   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
		   WHERE je.company = %s AND je.docstatus = 1 AND je.posting_date >= %s
		     AND (jea.debit_in_account_currency > 0 OR jea.credit_in_account_currency > 0)
		   ORDER BY jea.account, je.posting_date ASC""",
		(company, since),
		as_dict=True,
	)

	buckets = {}
	for r in rows:
		side = "DR" if flt(r.dr) > 0 else "CR"
		amt = round(flt(r.dr) if side == "DR" else flt(r.cr), 2)
		buckets.setdefault((r.account, side, amt), []).append(r)

	dups = []
	seen_pairs = set()
	for (acct, side, amt), items in buckets.items():
		if len(items) < 2:
			continue
		for i in range(len(items) - 1):
			a, b = items[i], items[i + 1]
			if a.name == b.name:
				continue
			diff = abs((getdate(b.posting_date) - getdate(a.posting_date)).days)
			if diff > 1:
				continue
			pair_key = tuple(sorted([a.name, b.name]))
			if pair_key in seen_pairs:
				continue
			seen_pairs.add(pair_key)
			dups.append(
				{
					"account": acct,
					"side": side,
					"amount": amt,
					"date_diff": diff,
					"je_a": a.name,
					"date_a": str(a.posting_date),
					"remark_a": (a.user_remark or "")[:70],
					"je_b": b.name,
					"date_b": str(b.posting_date),
					"remark_b": (b.user_remark or "")[:70],
				}
			)

	return {"ok": True, "can_write": can_write, "days": int(days or 90), "duplicates": dups[:50]}


@frappe.whitelist()
def get_tneb_anomalies(threshold_pct=40):
	"""Flag TNEB readings where latest units_consumed exceeds trailing average by > threshold_pct%."""
	portal_company, _can_write = _resolve_portal_company()
	pct_limit = max(10.0, flt(threshold_pct or 40))
	filters = {}
	if not has_cross_company_property_access() and portal_company:
		filters["owner_company"] = portal_company

	rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=["service_no", "property", "meter_label", "owner_company", "assessment_date", "units_consumed", "amount_to_be_paid"],
		order_by="service_no asc, assessment_date desc",
		limit_page_length=2000,
	)
	by_sn = {}
	for r in rows:
		by_sn.setdefault(r.service_no, []).append(r)

	anomalies = []
	for sn, list_r in by_sn.items():
		if len(list_r) < 3:
			continue
		latest = list_r[0]
		baseline = [flt(x.units_consumed or 0) for x in list_r[1:7] if flt(x.units_consumed or 0) > 0]
		if not baseline:
			continue
		avg_u = sum(baseline) / len(baseline)
		cur_u = flt(latest.units_consumed or 0)
		if avg_u <= 0 or cur_u <= 0:
			continue
		spike_pct = ((cur_u - avg_u) / avg_u) * 100.0
		if spike_pct >= pct_limit:
			anomalies.append(
				{
					"service_no": sn,
					"property": latest.property or sn,
					"meter_label": latest.meter_label or "",
					"owner_company": latest.owner_company or "",
					"assessment_date": str(latest.assessment_date),
					"units": round(cur_u, 1),
					"avg_units": round(avg_u, 1),
					"spike_pct": round(spike_pct, 1),
					"amount": round(flt(latest.amount_to_be_paid or 0), 2),
				}
			)

	anomalies.sort(key=lambda x: -x["spike_pct"])
	return {"ok": True, "threshold_pct": pct_limit, "anomalies": anomalies}


@frappe.whitelist(methods=["POST"])
def upload_statement_file(filename, content_b64, statement_rule):
	"""Upload a bank statement PDF/CSV/Excel directly into an Email Statement Log and parse it immediately."""
	from family_erp.tasks.email_statements import _save_private_attachment, parse_statement_log

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	if not statement_rule or not frappe.db.exists("Statement Email Rule", statement_rule):
		frappe.throw(_("Please select a valid Statement Email Rule."))
	rule_doc = frappe.get_doc("Statement Email Rule", statement_rule)
	if rule_doc.company != company:
		frappe.throw(_("Statement Rule belongs to another company."), frappe.PermissionError)

	clean_name = (filename or "statement.pdf").strip()
	if "," in (content_b64 or "") and content_b64.startswith("data:"):
		content_b64 = content_b64.split(",", 1)[1]
	raw_bytes = base64.b64decode(content_b64 or "")
	if not raw_bytes:
		frappe.throw(_("Uploaded file is empty."))

	fdoc = _save_private_attachment(clean_name, raw_bytes)
	log_doc = frappe.get_doc(
		{
			"doctype": "Email Statement Log",
			"message_id": f"manual-upload-{now_datetime().strftime('%Y%m%d%H%M%S')}-{frappe.generate_hash(length=6)}",
			"received_on": now_datetime(),
			"from_address": frappe.session.user,
			"subject": f"Manual Upload: {clean_name}",
			"statement_rule": rule_doc.name,
			"company": company,
			"target_account": rule_doc.target_account,
			"status": "Fetched",
			"attachment_file": fdoc.file_url,
			"file_hash": hashlib.sha256(raw_bytes).hexdigest(),
		}
	)
	log_doc.flags.ignore_permissions = True
	log_doc.insert()
	parse_statement_log(log_doc.name)
	frappe.db.commit()
	refreshed = frappe.get_doc("Email Statement Log", log_doc.name)
	return {
		"ok": True,
		"log_name": refreshed.name,
		"status": refreshed.status,
		"rows_parsed": refreshed.rows_parsed,
		"rows_skipped": refreshed.rows_skipped,
	}


@frappe.whitelist(methods=["POST"])
def bulk_tag_journal_entries(voucher_nos, tag):
	"""Add a tag to multiple submitted Journal Entries strictly within the user's locked company."""
	import json
	from family_erp.utils.tags import apply_tags_to_doc, parse_tags

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(voucher_nos, str):
		voucher_nos = json.loads(voucher_nos)
	if not isinstance(voucher_nos, list) or not voucher_nos:
		frappe.throw(_("Select at least one transaction."))

	tags = parse_tags(tag)
	if not tags:
		frappe.throw(_("Enter at least one tag."))

	clean_names = list(dict.fromkeys(str(v).strip() for v in voucher_nos if str(v).strip()))
	jes = frappe.get_all(
		"Journal Entry",
		filters={"name": ["in", clean_names], "company": company, "docstatus": 1},
		pluck="name",
	)
	for je_name in jes:
		apply_tags_to_doc("Journal Entry", je_name, tags)

	frappe.db.commit()
	return {"ok": True, "updated": len(jes), "tags": tags}


@frappe.whitelist(methods=["POST"])
def bulk_apply_rules_to_jes(voucher_nos):
	"""Re-evaluate active automation rules against selected submitted Journal Entries in the locked company."""
	import json
	from family_erp.api.automation_rules import apply_automation_rules_to_je

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(voucher_nos, str):
		voucher_nos = json.loads(voucher_nos)
	if not isinstance(voucher_nos, list) or not voucher_nos:
		frappe.throw(_("Select at least one transaction."))

	clean_names = list(dict.fromkeys(str(v).strip() for v in voucher_nos if str(v).strip()))
	jes = frappe.get_all(
		"Journal Entry",
		filters={"name": ["in", clean_names], "company": company, "docstatus": 1},
		pluck="name",
	)
	matched_count = 0
	for je_name in jes:
		doc = frappe.get_doc("Journal Entry", je_name)
		applied = apply_automation_rules_to_je(doc)
		if applied:
			matched_count += 1

	frappe.db.commit()
	return {"ok": True, "scanned": len(jes), "matched": matched_count}
