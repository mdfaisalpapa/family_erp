# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from family_erp.api.portal_common import (
	escape_like as _escape_like,
	resolve_portal_company as _resolve_portal_company,
	validate_account_belongs_to as _validate_account_belongs_to,
)


def _sync_statement_log_counters_sql(log_name):
	"""Recalculate rows_imported, rows_skipped, and status directly from tabStatement Staged Row."""
	counts = frappe.db.sql(
		"""SELECT
				SUM(CASE WHEN stage_status = 'Imported' THEN 1 ELSE 0 END) AS imp,
				SUM(CASE WHEN stage_status IN ('Duplicate', 'Skipped') THEN 1 ELSE 0 END) AS skp,
				SUM(CASE WHEN COALESCE(stage_status, 'Pending') = 'Pending' THEN 1 ELSE 0 END) AS pnd,
				SUM(CASE WHEN stage_status = 'Error' THEN 1 ELSE 0 END) AS err,
				COUNT(*) AS tot
			FROM `tabStatement Staged Row`
			WHERE parent = %s AND parenttype = 'Email Statement Log'""",
		(log_name,),
		as_dict=True,
	)[0]
	total_imported = cint(counts.imp)
	total_skipped = cint(counts.skp)
	has_pending = cint(counts.pnd) > 0
	has_error = cint(counts.err) > 0
	has_rows = cint(counts.tot) > 0

	if total_imported and (has_pending or has_error):
		status = "Partial"
	elif total_imported:
		status = "Imported"
	elif has_error:
		status = "Failed"
	elif has_rows:
		status = "Parsed"
	else:
		status = "Fetched"

	frappe.db.set_value(
		"Email Statement Log",
		log_name,
		{"rows_imported": total_imported, "rows_skipped": total_skipped, "status": status},
		update_modified=True,
	)


def _sync_statement_log_counters(log_doc):
	"""Recalculates rows_imported, rows_skipped, and log status from staged_rows."""
	rows = list(log_doc.staged_rows or [])
	total_imported = sum(1 for r in rows if r.stage_status == "Imported")
	total_skipped = sum(1 for r in rows if r.stage_status in ("Duplicate", "Skipped"))
	has_pending = any((r.stage_status or "Pending") == "Pending" for r in rows)
	has_error = any(r.stage_status == "Error" for r in rows)

	log_doc.rows_imported = total_imported
	log_doc.rows_skipped = total_skipped
	if total_imported and (has_pending or has_error):
		log_doc.status = "Partial"
	elif total_imported:
		log_doc.status = "Imported"
	elif has_error:
		log_doc.status = "Failed"
	elif rows:
		log_doc.status = "Parsed"
	else:
		log_doc.status = "Fetched"


@frappe.whitelist()
def get_pending_staged_rows(limit=300, status_filter="all", target_account=None, search=None):
	"""Return Pending/Error staged rows across all Email Statement Logs for the locked company."""
	company, can_write = _resolve_portal_company()
	lim = max(1, min(int(limit or 300), 500))

	summary_row = frappe.db.sql(
		"""SELECT
				COUNT(*) AS total,
				SUM(CASE WHEN r.stage_status = 'Error' THEN 1 ELSE 0 END) AS error_count,
				SUM(CASE WHEN r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') != '' THEN 1 ELSE 0 END) AS ready_count,
				SUM(CASE WHEN r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') = '' THEN 1 ELSE 0 END) AS unmatched_count,
				COUNT(DISTINCT r.parent) AS log_count
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE l.company = %s
			  AND r.stage_status IN ('Pending', 'Error')""",
		(company,),
		as_dict=True,
	)[0]

	target_accounts = frappe.db.sql(
		"""SELECT r.target_account AS account, COUNT(*) AS count
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE l.company = %s
			  AND r.stage_status IN ('Pending', 'Error')
			  AND COALESCE(r.target_account, '') != ''
			GROUP BY r.target_account
			ORDER BY count DESC, r.target_account ASC""",
		(company,),
		as_dict=True,
	)

	where_parts = ["l.company = %s", "r.stage_status IN ('Pending', 'Error')"]
	params = [company]

	sf = (status_filter or "all").strip().lower()
	if sf == "ready":
		where_parts.append("r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') != ''")
	elif sf == "unmatched":
		where_parts.append("r.stage_status = 'Pending' AND COALESCE(r.suggested_account, '') = ''")
	elif sf == "error":
		where_parts.append("r.stage_status = 'Error'")

	if target_account and str(target_account).strip():
		where_parts.append("r.target_account = %s")
		params.append(str(target_account).strip())

	if search and str(search).strip():
		like = f"%{_escape_like(str(search).strip())}%"
		where_parts.append(
			"(r.narration LIKE %s ESCAPE '\\\\' OR COALESCE(r.reference_no, '') LIKE %s ESCAPE '\\\\' OR COALESCE(l.subject, '') LIKE %s ESCAPE '\\\\' OR COALESCE(r.suggested_account, '') LIKE %s ESCAPE '\\\\')"
		)
		params.extend([like, like, like, like])

	params.append(lim)
	rows = frappe.db.sql(
		f"""SELECT
				r.name,
				r.parent AS log_name,
				l.subject AS log_subject,
				l.received_on AS log_received_on,
				r.line_no,
				r.tx_date,
				r.tx_type,
				r.orig_tx_type,
				r.amount,
				r.narration,
				r.reference_no,
				r.target_account,
				r.suggested_account,
				r.stage_status,
				r.notes,
				r.family_company,
				r.family_tx_type,
				r.splits_json
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE {' AND '.join(where_parts)}
			ORDER BY r.tx_date DESC, r.parent DESC, r.line_no ASC
			LIMIT %s""",
		tuple(params),
		as_dict=True,
	)

	for r in rows:
		r["tx_date"] = str(r["tx_date"]) if r.get("tx_date") else ""
		r["log_received_on"] = str(r["log_received_on"]) if r.get("log_received_on") else ""
		r["amount"] = flt(r.get("amount") or 0)

	return {
		"ok": True,
		"company": company,
		"can_write": can_write,
		"summary": {
			"total": cint(summary_row.get("total") or 0),
			"ready": cint(summary_row.get("ready_count") or 0),
			"unmatched": cint(summary_row.get("unmatched_count") or 0),
			"error": cint(summary_row.get("error_count") or 0),
			"log_count": cint(summary_row.get("log_count") or 0),
		},
		"target_accounts": target_accounts,
		"rows": rows,
	}


@frappe.whitelist(methods=["POST"])
def bulk_import_pending_rows(row_names):
	"""Import selected Pending/Error staged rows across multiple Email Statement Logs."""
	from family_erp.tasks.email_statements import _create_ledger_entry_for_row, _strip_html

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(row_names, str):
		try:
			row_names = json.loads(row_names)
		except (ValueError, TypeError):
			frappe.throw(_("Invalid row_names JSON payload."))
	if not isinstance(row_names, list) or not row_names:
		frappe.throw(_("Select at least one staged row to import."))

	clean_names = list(dict.fromkeys(str(n).strip() for n in row_names if str(n).strip()))
	if not clean_names:
		frappe.throw(_("Select at least one staged row to import."))

	row_meta = frappe.get_all(
		"Statement Staged Row",
		filters={"name": ["in", clean_names], "parenttype": "Email Statement Log"},
		fields=["name", "parent"],
		limit_page_length=len(clean_names),
	)
	if not row_meta:
		return {"ok": True, "imported": 0, "skipped": 0, "unmatched": 0, "errors": 0, "error_messages": []}

	by_log = {}
	for rm in row_meta:
		by_log.setdefault(rm.parent, set()).add(rm.name)

	imported = 0
	skipped = 0
	unmatched = 0
	errors = 0
	error_messages = []

	for log_name in sorted(by_log.keys()):
		target_row_names = by_log[log_name]
		locked_parent = frappe.db.sql(
			"SELECT name, company FROM `tabEmail Statement Log` WHERE name = %s FOR UPDATE",
			(log_name,),
			as_dict=True,
		)
		if not locked_parent:
			continue
		if locked_parent[0].company != company:
			frappe.throw(_("Statement Log '{0}' belongs to another company.").format(log_name), frappe.PermissionError)

		locked_rows = frappe.db.sql(
			"""SELECT name, stage_status
			   FROM `tabStatement Staged Row`
			   WHERE parent = %s AND parenttype = 'Email Statement Log' AND name IN %s
			   FOR UPDATE""",
			(log_name, tuple(target_row_names)),
			as_dict=True,
		)
		eligible_names = {r.name for r in locked_rows if (r.stage_status or "Pending") in ("Pending", "Error")}
		if not eligible_names:
			continue

		log_doc = frappe.get_doc("Email Statement Log", log_name)
		touched = False
		for idx, row in enumerate(log_doc.staged_rows, start=1):
			if row.name not in eligible_names:
				continue
			touched = True
			sp_name = f"bulk_imp_{frappe.scrub(log_name)[:18]}_{idx}"
			try:
				frappe.db.savepoint(sp_name)
				ref_doctype, ref_name = _create_ledger_entry_for_row(log_doc, row)
				if ref_doctype == "Skipped":
					row.stage_status = "Skipped"
					row.notes = ref_name or "Skipped by rule"
					row.db_set({"stage_status": row.stage_status, "notes": row.notes}, update_modified=False)
					skipped += 1
					continue
				if ref_doctype == "Unmatched":
					row.notes = ref_name or "No counter account resolved"
					row.db_set({"notes": row.notes}, update_modified=False)
					unmatched += 1
					continue
				row.stage_status = "Imported"
				row.imported_reference = f"{ref_doctype}: {ref_name}"
				row.notes = ""
				row.db_set(
					{
						"stage_status": row.stage_status,
						"imported_reference": row.imported_reference,
						"notes": row.notes,
					},
					update_modified=False,
				)
				imported += 1
			except Exception as exc:
				frappe.db.rollback(save_point=sp_name)
				err_notes = str(exc)[:500]
				frappe.db.set_value(
					"Statement Staged Row",
					row.name,
					{"stage_status": "Error", "notes": err_notes},
					update_modified=False,
				)
				errors += 1
				clean_err = " ".join(_strip_html(str(exc)).split())[:200]
				if clean_err and clean_err not in error_messages and len(error_messages) < 5:
					error_messages.append(clean_err)
				frappe.log_error(
					title=f"Bulk statement row import failed: {log_name} row {idx}",
					message=f"{exc}\n{frappe.get_traceback()}",
				)

		if touched:
			_sync_statement_log_counters_sql(log_name)

	frappe.db.commit()
	return {
		"ok": True,
		"imported": imported,
		"skipped": skipped,
		"unmatched": unmatched,
		"errors": errors,
		"error_messages": error_messages,
	}


@frappe.whitelist(methods=["POST"])
def bulk_skip_pending_rows(row_names, skip=1):
	"""Skip or unskip selected staged rows across multiple Email Statement Logs."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	if isinstance(row_names, str):
		try:
			row_names = json.loads(row_names)
		except (ValueError, TypeError):
			frappe.throw(_("Invalid row_names JSON payload."))
	if not isinstance(row_names, list) or not row_names:
		frappe.throw(_("Select at least one staged row."))

	clean_names = list(dict.fromkeys(str(n).strip() for n in row_names if str(n).strip()))
	if not clean_names:
		frappe.throw(_("Select at least one staged row."))
	mark_skip = bool(cint(skip))
	row_meta = frappe.get_all(
		"Statement Staged Row",
		filters={"name": ["in", clean_names], "parenttype": "Email Statement Log"},
		fields=["name", "parent"],
		limit_page_length=len(clean_names),
	)
	by_log = {}
	for rm in row_meta:
		by_log.setdefault(rm.parent, set()).add(rm.name)

	updated = 0
	for log_name in sorted(by_log.keys()):
		target_row_names = by_log[log_name]
		locked_parent = frappe.db.sql(
			"SELECT name, company FROM `tabEmail Statement Log` WHERE name = %s FOR UPDATE",
			(log_name,),
			as_dict=True,
		)
		if not locked_parent:
			continue
		if locked_parent[0].company != company:
			frappe.throw(_("Statement Log '{0}' belongs to another company.").format(log_name), frappe.PermissionError)

		locked_rows = frappe.db.sql(
			"""SELECT name, stage_status, notes
			   FROM `tabStatement Staged Row`
			   WHERE parent = %s AND parenttype = 'Email Statement Log' AND name IN %s
			   FOR UPDATE""",
			(log_name, tuple(target_row_names)),
			as_dict=True,
		)

		changed = False
		for row in locked_rows:
			if row.stage_status in ("Imported", "Duplicate"):
				continue
			if mark_skip and row.stage_status != "Skipped":
				frappe.db.set_value(
					"Statement Staged Row",
					row.name,
					{"stage_status": "Skipped", "notes": "Skipped from Pending Inbox"},
					update_modified=False,
				)
				changed = True
				updated += 1
			elif not mark_skip and row.stage_status == "Skipped":
				new_notes = "" if (row.notes or "").strip() == "Skipped from Pending Inbox" else (row.notes or "")
				frappe.db.set_value(
					"Statement Staged Row",
					row.name,
					{"stage_status": "Pending", "notes": new_notes},
					update_modified=False,
				)
				changed = True
				updated += 1

		if changed:
			_sync_statement_log_counters_sql(log_name)

	return {"ok": True, "updated": updated}


@frappe.whitelist()
def find_transfer_pair_candidates(days_window=3):
	"""Detect opposite-direction Pending staged rows across different accounts matching amount within +/- days_window."""
	from frappe.utils import getdate

	company, can_write = _resolve_portal_company()
	window = max(0, min(cint(days_window if days_window is not None else 3), 14))

	rows = frappe.db.sql(
		"""SELECT
				r.name, r.parent AS log_name, l.subject AS log_subject,
				r.tx_date, r.tx_type, r.orig_tx_type, r.amount,
				r.narration, r.reference_no, r.target_account, r.suggested_account
			FROM `tabStatement Staged Row` r
			INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
			WHERE l.company = %s
			  AND r.stage_status = 'Pending'
			  AND COALESCE(r.target_account, '') != ''
			  AND r.amount > 0
			ORDER BY r.tx_date ASC, r.creation ASC""",
		(company,),
		as_dict=True,
	)

	outflows = []
	inflows_by_amt = {}
	for r in rows:
		r["tx_date_str"] = str(r["tx_date"]) if r.get("tx_date") else ""
		r["tx_date_obj"] = getdate(r["tx_date"]) if r.get("tx_date") else None
		r["amount"] = round(flt(r.get("amount") or 0), 2)
		direction = (r.get("orig_tx_type") or r.get("tx_type") or "").strip()
		if direction == "Expense":
			outflows.append(r)
		elif direction == "Income" and r["tx_date_obj"]:
			inflows_by_amt.setdefault(r["amount"], []).append(r)

	used_in = set()
	pairs = []
	for o in outflows:
		if not o["tx_date_obj"]:
			continue
		candidates = inflows_by_amt.get(o["amount"])
		if not candidates:
			continue
		best = None
		best_score = None
		o_ref = (o.get("reference_no") or "").strip().lower()
		for i in candidates:
			if i["name"] in used_in:
				continue
			if i["target_account"] == o["target_account"]:
				continue
			diff_days = abs((o["tx_date_obj"] - i["tx_date_obj"]).days)
			if diff_days > window:
				continue
			i_ref = (i.get("reference_no") or "").strip().lower()
			ref_match = bool(o_ref and i_ref and o_ref == i_ref)
			# Lower score is better: prioritize exact ref match, then closest date
			score = (0 if ref_match else 1, diff_days)
			if best_score is None or score < best_score:
				best = (i, diff_days, ref_match)
				best_score = score
		if best:
			in_row, diff_days, ref_match = best
			used_in.add(in_row["name"])
			pairs.append(
				{
					"amount": o["amount"],
					"date_diff": diff_days,
					"ref_match": ref_match,
					"confidence": "High" if (ref_match or diff_days == 0) else "Medium",
					"out_row": {
						"name": o["name"],
						"log_name": o["log_name"],
						"tx_date": o["tx_date_str"],
						"target_account": o["target_account"],
						"narration": (o.get("narration") or "")[:90],
						"reference_no": o.get("reference_no") or "",
					},
					"in_row": {
						"name": in_row["name"],
						"log_name": in_row["log_name"],
						"tx_date": in_row["tx_date_str"],
						"target_account": in_row["target_account"],
						"narration": (in_row.get("narration") or "")[:90],
						"reference_no": in_row.get("reference_no") or "",
					},
				}
			)

	return {"ok": True, "can_write": can_write, "days_window": window, "pairs": pairs}


@frappe.whitelist(methods=["POST"])
def link_and_import_transfer_pair(out_row_name, in_row_name):
	"""Create a single Transfer Journal Entry matching two opposite Pending staged rows and mark both resolved."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	out_name = (out_row_name or "").strip()
	in_name = (in_row_name or "").strip()
	if not out_name or not in_name or out_name == in_name:
		frappe.throw(_("Select two distinct staged rows to link."))

	meta = frappe.get_all(
		"Statement Staged Row",
		filters={"name": ["in", [out_name, in_name]], "parenttype": "Email Statement Log"},
		fields=["name", "parent"],
	)
	meta_map = {m.name: m.parent for m in meta}
	if out_name not in meta_map or in_name not in meta_map:
		frappe.throw(_("One or both staged rows were not found."), frappe.DoesNotExistError)

	out_log_name = meta_map[out_name]
	in_log_name = meta_map[in_name]

	# Lock parent logs and child rows in deterministic order to avoid deadlocks and double-imports
	parent_names = sorted({out_log_name, in_log_name})
	locked_logs = frappe.db.sql(
		"SELECT name, company, target_account FROM `tabEmail Statement Log` WHERE name IN %s ORDER BY name ASC FOR UPDATE",
		(tuple(parent_names),),
		as_dict=True,
	)
	log_map = {l.name: l for l in locked_logs}
	out_log = log_map.get(out_log_name)
	in_log = log_map.get(in_log_name)
	if not out_log or not in_log:
		frappe.throw(_("One or both parent statement logs were not found."), frappe.DoesNotExistError)
	if out_log.company != company or in_log.company != company:
		frappe.throw(_("Statement rows belong to another company."), frappe.PermissionError)

	locked_rows = frappe.db.sql(
		"""SELECT name, parent, stage_status, tx_type, orig_tx_type, amount, tx_date,
		          reference_no, narration, target_account
		   FROM `tabStatement Staged Row`
		   WHERE name IN %s AND parenttype = 'Email Statement Log'
		   ORDER BY name ASC FOR UPDATE""",
		(tuple(sorted([out_name, in_name])),),
		as_dict=True,
	)
	row_map = {r.name: r for r in locked_rows}
	out_row = row_map.get(out_name)
	in_row = row_map.get(in_name)
	if not out_row or not in_row:
		frappe.throw(_("Staged row missing on parent log."), frappe.DoesNotExistError)
	if out_row.stage_status != "Pending" or in_row.stage_status != "Pending":
		frappe.throw(_("Both staged rows must be Pending to link as a transfer."))

	out_dir = (out_row.orig_tx_type or out_row.tx_type or "").strip()
	in_dir = (in_row.orig_tx_type or in_row.tx_type or "").strip()
	if out_dir != "Expense" or in_dir != "Income":
		frappe.throw(_("Outflow row must be Expense and inflow row must be Income."))

	src_acc = (out_row.target_account or out_log.target_account or "").strip()
	dst_acc = (in_row.target_account or in_log.target_account or "").strip()
	if not src_acc or not dst_acc or src_acc == dst_acc:
		frappe.throw(_("Transfer pair must involve two different accounts."))
	_validate_account_belongs_to(src_acc, company, "Source Account")
	_validate_account_belongs_to(dst_acc, company, "Destination Account")

	amt = round(flt(out_row.amount or 0), 2)
	if amt <= 0 or abs(amt - round(flt(in_row.amount or 0), 2)) >= 0.01:
		frappe.throw(_("Transfer pair amounts do not match."))

	post_date = str(out_row.tx_date or in_row.tx_date)
	ref_no = ((out_row.reference_no or "").strip() or (in_row.reference_no or "").strip())[:140]
	remark = f"Transfer Pair: {src_acc} -> {dst_acc}"
	narr = (out_row.narration or in_row.narration or "").strip()
	if narr:
		remark = f"{remark} | {narr[:120]}"

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.company = company
	je.posting_date = post_date
	je.user_remark = remark
	if ref_no:
		je.cheque_no = ref_no
		je.cheque_date = post_date
	je.append("accounts", {"account": dst_acc, "debit_in_account_currency": amt, "credit_in_account_currency": 0})
	je.append("accounts", {"account": src_acc, "debit_in_account_currency": 0, "credit_in_account_currency": amt})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()

	frappe.db.set_value(
		"Statement Staged Row",
		out_name,
		{
			"stage_status": "Imported",
			"tx_type": "Transfer",
			"suggested_account": dst_acc,
			"imported_reference": f"Journal Entry: {je.name}",
			"notes": f"Transfer pair matched with {in_log_name}",
		},
		update_modified=False,
	)
	frappe.db.set_value(
		"Statement Staged Row",
		in_name,
		{
			"stage_status": "Skipped",
			"tx_type": "Transfer",
			"suggested_account": src_acc,
			"imported_reference": f"Journal Entry: {je.name}",
			"notes": f"Matched transfer pair ({je.name})",
		},
		update_modified=False,
	)

	for pname in parent_names:
		_sync_statement_log_counters_sql(pname)

	return {"ok": True, "journal_entry": je.name, "amount": amt, "from_account": src_acc, "to_account": dst_acc}


@frappe.whitelist(methods=["POST"])
def rerun_rules_on_pending():
	"""Re-evaluate cross-log refunds and active automation rules against all Pending staged rows for the locked company."""
	from family_erp.tasks.email_statements import (
		_append_property_to_narration,
		_merge_row_note,
		_resolve_cross_log_refund,
		_resolve_family_mapping_for_account,
		_resolve_gyftr_voucher_addition,
		_resolve_property_utility_row,
	)
	from family_erp.utils.rules_engine import evaluate_rules

	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)

	log_names = frappe.db.sql(
		"""SELECT DISTINCT r.parent
		   FROM `tabStatement Staged Row` r
		   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
		   WHERE l.company = %s AND r.stage_status = 'Pending'""",
		(company,),
		pluck=True,
	)

	scanned = 0
	updated = 0
	skipped = 0
	for log_name in log_names:
		frappe.db.sql("SELECT name FROM `tabEmail Statement Log` WHERE name = %s FOR UPDATE", (log_name,))
		log_doc = frappe.get_doc("Email Statement Log", log_name)
		changed = False
		for row in log_doc.staged_rows:
			if row.stage_status != "Pending":
				continue
			scanned += 1
			target_acc = (row.target_account or log_doc.target_account or "").strip()
			eff_type = (row.orig_tx_type or row.tx_type or "Expense").strip()
			ref_no = (row.reference_no or "").strip()
			desc = (row.narration or "").strip()
			if ref_no:
				desc = f"{desc} [Ref: {ref_no}]" if desc else f"Ref: {ref_no}"

			if eff_type == "Income" and ref_no:
				xref = _resolve_cross_log_refund(
					ref_no, target_acc, company, row.amount, exclude_log=log_doc.name
				)
				if xref:
					new_note = _merge_row_note(row.notes, xref["note"])
					if (
						row.stage_status != xref["stage_status"]
						or row.tx_type != xref["tx_type"]
						or (xref["suggested_account"] and row.suggested_account != xref["suggested_account"])
						or (row.notes or "") != new_note
					):
						row.stage_status = xref["stage_status"]
						if xref["suggested_account"]:
							row.suggested_account = xref["suggested_account"]
						row.tx_type = xref["tx_type"]
						if xref["family_company"]:
							row.family_company = xref["family_company"]
							row.family_tx_type = xref["family_tx_type"] or "Refund on Behalf"
						row.notes = new_note
						changed = True
						updated += 1
						if row.stage_status == "Skipped":
							skipped += 1
					continue

			if eff_type == "Income" and ref_no:
				gmatch = _resolve_gyftr_voucher_addition(
					ref_no, company, row.narration, exclude_log=log_doc.name
				)
				if gmatch:
					new_note = _merge_row_note(row.notes, gmatch["note"])
					if (
						row.tx_type != gmatch["tx_type"]
						or row.suggested_account != gmatch["suggested_account"]
						or (row.notes or "") != new_note
					):
						row.tx_type = gmatch["tx_type"]
						row.suggested_account = gmatch["suggested_account"]
						row.notes = new_note
						changed = True
						updated += 1
					continue

			if eff_type == "Expense":
				util_match = _resolve_property_utility_row(
					row.narration, row.tx_date, row.amount, eff_type, company, ref_no
				)
				if util_match:
					new_note = _merge_row_note(row.notes, util_match["note"])
					new_narr = _append_property_to_narration(row.narration, util_match)
					if (
						row.tx_type != util_match["tx_type"]
						or row.suggested_account != util_match["suggested_account"]
						or (row.family_company or "") != (util_match["family_company"] or "")
						or (row.narration or "") != new_narr
						or (row.notes or "") != new_note
					):
						row.tx_type = util_match["tx_type"]
						row.suggested_account = util_match["suggested_account"]
						row.family_company = util_match["family_company"]
						row.family_tx_type = util_match["family_tx_type"] or "Expense Paid on Behalf"
						row.narration = new_narr
						row.notes = new_note
						changed = True
						updated += 1
					continue

			payload = {
				"company": company,
				"transaction_type": eff_type or "Expense",
				"description": desc,
				"amount": flt(row.amount or 0),
				"source_account": target_acc if eff_type != "Income" else "",
				"destination_account": target_acc if eff_type == "Income" else "",
				"notes": desc,
				"tags": [],
			}
			res = evaluate_rules(payload, company=company)
			matched = res.get("matched_rules") or []
			if not matched:
				continue
			rule_titles = ", ".join(m.get("title") or m.get("rule_name") or "" for m in matched if (m.get("title") or m.get("rule_name")))
			if res.get("skipped"):
				row.stage_status = "Skipped"
				row.notes = _merge_row_note(row.notes, f"Skipped by rule: {rule_titles}")
				changed = True
				skipped += 1
				updated += 1
				continue
			after = res.get("payload") or {}
			new_type = after.get("transaction_type") or eff_type or row.tx_type
			if eff_type == "Income":
				new_counter = (after.get("source_account") or "").strip()
			elif new_type == "Transfer":
				new_counter = (after.get("destination_account") or after.get("source_account") or "").strip()
			else:
				new_counter = (after.get("destination_account") or "").strip()
			if new_counter == target_acc:
				new_counter = (after.get("source_account") or "").strip()
			if new_counter and new_counter != target_acc:
				if new_counter != (row.suggested_account or "").strip() or new_type != row.tx_type:
					row.suggested_account = new_counter
					row.tx_type = new_type
					fam_map = _resolve_family_mapping_for_account(company, new_counter)
					if fam_map:
						row.tx_type = "Family"
						row.family_company = fam_map.family_company
						row.family_tx_type = "Settlement Received" if eff_type == "Income" else "Expense Paid on Behalf"
					elif new_type != "Family":
						row.family_company = ""
						row.family_tx_type = ""
					row.notes = _merge_row_note(row.notes, f"Rule: {rule_titles}")
					changed = True
					updated += 1
		if changed:
			_sync_statement_log_counters(log_doc)
			log_doc.flags.ignore_permissions = True
			log_doc.save()

	return {"ok": True, "scanned": scanned, "updated": updated, "skipped": skipped}


@frappe.whitelist()
def find_transfer_je_matches(days_window=3):
	"""Find Pending staged rows that match an already-submitted opposite-leg Journal Entry on another account."""
	from frappe.utils import add_days

	company, can_write = _resolve_portal_company()
	window = max(0, min(cint(days_window if days_window is not None else 3), 14))

	rows = frappe.db.sql(
		"""SELECT r.name, r.parent AS log_name, r.tx_date, r.tx_type, r.orig_tx_type,
		          r.amount, r.narration, r.reference_no, r.target_account
		   FROM `tabStatement Staged Row` r
		   INNER JOIN `tabEmail Statement Log` l ON l.name = r.parent
		   WHERE l.company = %s AND r.stage_status = 'Pending' AND r.amount > 0
		     AND COALESCE(r.target_account, '') != ''
		   ORDER BY r.tx_date DESC LIMIT 200""",
		(company,),
		as_dict=True,
	)

	matches = []
	valid_rows = [r for r in rows if r.tx_date]
	if valid_rows:
		min_dt = add_days(min(getdate(r.tx_date) for r in valid_rows), -window)
		max_dt = add_days(max(getdate(r.tx_date) for r in valid_rows), window)
		je_lines = frappe.db.sql(
			"""SELECT je.name, je.posting_date, je.user_remark, jea.account,
			          ROUND(jea.debit_in_account_currency, 2) AS dr,
			          ROUND(jea.credit_in_account_currency, 2) AS cr
			   FROM `tabJournal Entry` je
			   INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
			   INNER JOIN `tabAccount` acc ON acc.name = jea.account
			   WHERE je.company = %s AND je.docstatus = 1
			     AND acc.root_type IN ('Asset', 'Liability')
			     AND je.posting_date BETWEEN %s AND %s
			     AND (jea.debit_in_account_currency > 0 OR jea.credit_in_account_currency > 0)
			   ORDER BY je.posting_date DESC
			   LIMIT 5000""",
			(company, min_dt, max_dt),
			as_dict=True,
		)
		by_side_amt = {"dr": {}, "cr": {}}
		for jl in je_lines:
			d_obj = getdate(jl.posting_date)
			dr = round(flt(jl.dr), 2)
			cr = round(flt(jl.cr), 2)
			if dr > 0:
				by_side_amt["dr"].setdefault(dr, []).append((d_obj, jl))
			if cr > 0:
				by_side_amt["cr"].setdefault(cr, []).append((d_obj, jl))

		for r in valid_rows:
			amt = round(flt(r.amount or 0), 2)
			r_dt = getdate(r.tx_date)
			eff = (r.orig_tx_type or r.tx_type or "Expense").strip()
			# Pending outflow matches an existing JE that DEBITED another account; inflow matches CREDIT
			opp_side = "dr" if eff == "Expense" else "cr"
			candidates = by_side_amt[opp_side].get(amt) or []
			hit = None
			for d_obj, jl in candidates:
				if jl.account == r.target_account:
					continue
				if abs((d_obj - r_dt).days) <= window:
					hit = jl
					break
			if hit:
				matches.append(
					{
						"row_name": r.name,
						"log_name": r.log_name,
						"tx_date": str(r.tx_date or ""),
						"tx_type": eff,
						"amount": amt,
						"target_account": r.target_account,
						"narration": (r.narration or "")[:80],
						"je_name": hit.name,
						"je_date": str(hit.posting_date or ""),
						"je_account": hit.account,
						"je_remark": (hit.user_remark or "")[:80],
					}
				)
	return {"ok": True, "can_write": can_write, "matches": matches}
