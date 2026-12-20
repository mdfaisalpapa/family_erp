# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company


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
		like = f"%{str(search).strip()}%"
		where_parts.append(
			"(r.narration LIKE %s OR COALESCE(r.reference_no, '') LIKE %s OR COALESCE(l.subject, '') LIKE %s OR COALESCE(r.suggested_account, '') LIKE %s)"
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
		row_names = json.loads(row_names)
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

	for log_name, target_row_names in by_log.items():
		log_doc = frappe.get_doc("Email Statement Log", log_name)
		if log_doc.company != company:
			frappe.throw(_("Statement Log '{0}' belongs to another company.").format(log_name), frappe.PermissionError)

		touched = False
		for idx, row in enumerate(log_doc.staged_rows, start=1):
			if row.name not in target_row_names or row.stage_status not in ("Pending", "Error"):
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
				row.stage_status = "Error"
				row.notes = str(exc)[:500]
				row.db_set({"stage_status": row.stage_status, "notes": row.notes}, update_modified=False)
				errors += 1
				clean_err = " ".join(_strip_html(str(exc)).split())[:200]
				if clean_err and clean_err not in error_messages and len(error_messages) < 5:
					error_messages.append(clean_err)
				frappe.log_error(
					title=f"Bulk statement row import failed: {log_name} row {idx}",
					message=f"{exc}\n{frappe.get_traceback()}",
				)

		if touched:
			_sync_statement_log_counters(log_doc)
			log_doc.flags.ignore_permissions = True
			log_doc.save()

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
		row_names = json.loads(row_names)
	if not isinstance(row_names, list) or not row_names:
		frappe.throw(_("Select at least one staged row."))

	clean_names = list(dict.fromkeys(str(n).strip() for n in row_names if str(n).strip()))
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
	for log_name, target_row_names in by_log.items():
		log_doc = frappe.get_doc("Email Statement Log", log_name)
		if log_doc.company != company:
			frappe.throw(_("Statement Log '{0}' belongs to another company.").format(log_name), frappe.PermissionError)

		changed = False
		for row in log_doc.staged_rows:
			if row.name not in target_row_names:
				continue
			if row.stage_status in ("Imported", "Duplicate"):
				continue
			if mark_skip and row.stage_status != "Skipped":
				row.stage_status = "Skipped"
				row.notes = "Skipped from Pending Inbox"
				changed = True
				updated += 1
			elif not mark_skip and row.stage_status == "Skipped":
				row.stage_status = "Pending"
				if (row.notes or "").strip() == "Skipped from Pending Inbox":
					row.notes = ""
				changed = True
				updated += 1

		if changed:
			_sync_statement_log_counters(log_doc)
			log_doc.flags.ignore_permissions = True
			log_doc.save()

	frappe.db.commit()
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
	inflows = []
	for r in rows:
		r["tx_date_str"] = str(r["tx_date"]) if r.get("tx_date") else ""
		r["tx_date_obj"] = getdate(r["tx_date"]) if r.get("tx_date") else None
		r["amount"] = round(flt(r.get("amount") or 0), 2)
		direction = (r.get("orig_tx_type") or r.get("tx_type") or "").strip()
		if direction == "Expense":
			outflows.append(r)
		elif direction == "Income":
			inflows.append(r)

	used_in = set()
	pairs = []
	for o in outflows:
		if not o["tx_date_obj"]:
			continue
		best = None
		best_score = None
		o_ref = (o.get("reference_no") or "").strip().lower()
		for i in inflows:
			if i["name"] in used_in or not i["tx_date_obj"]:
				continue
			if i["target_account"] == o["target_account"]:
				continue
			if abs(i["amount"] - o["amount"]) >= 0.01:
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
	out_log = frappe.get_doc("Email Statement Log", out_log_name)
	in_log = out_log if in_log_name == out_log_name else frappe.get_doc("Email Statement Log", in_log_name)
	if out_log.company != company or in_log.company != company:
		frappe.throw(_("Statement rows belong to another company."), frappe.PermissionError)

	out_row = next((r for r in out_log.staged_rows if r.name == out_name), None)
	in_row = next((r for r in in_log.staged_rows if r.name == in_name), None)
	if not out_row or not in_row:
		frappe.throw(_("Staged row missing on parent log."), frappe.DoesNotExistError)
	if out_row.stage_status != "Pending" or in_row.stage_status != "Pending":
		frappe.throw(_("Both staged rows must be Pending to link as a transfer."))

	src_acc = (out_row.target_account or out_log.target_account or "").strip()
	dst_acc = (in_row.target_account or in_log.target_account or "").strip()
	if not src_acc or not dst_acc or src_acc == dst_acc:
		frappe.throw(_("Transfer pair must involve two different accounts."))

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

	out_row.stage_status = "Imported"
	out_row.tx_type = "Transfer"
	out_row.suggested_account = dst_acc
	out_row.imported_reference = f"Journal Entry: {je.name}"
	out_row.notes = f"Transfer pair matched with {in_log_name}"

	in_row.stage_status = "Skipped"
	in_row.tx_type = "Transfer"
	in_row.suggested_account = src_acc
	in_row.imported_reference = f"Journal Entry: {je.name}"
	in_row.notes = f"Matched transfer pair ({je.name})"

	_sync_statement_log_counters(out_log)
	out_log.flags.ignore_permissions = True
	out_log.save()
	if in_log is not out_log:
		_sync_statement_log_counters(in_log)
		in_log.flags.ignore_permissions = True
		in_log.save()

	frappe.db.commit()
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
				"transaction_type": row.tx_type or "Expense",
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
				row.notes = _merge_row_note(row.notes, f"Rule: {rule_titles} (skipped)")
				changed = True
				skipped += 1
				updated += 1
				continue
			after = res.get("payload") or {}
			new_type = after.get("transaction_type") or row.tx_type
			if eff_type == "Income":
				new_counter = (after.get("source_account") or "").strip()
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
					row.notes = _merge_row_note(row.notes, f"Rule: {rule_titles}")
					changed = True
					updated += 1
		if changed:
			_sync_statement_log_counters(log_doc)
			log_doc.flags.ignore_permissions = True
			log_doc.save()

	frappe.db.commit()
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
	for r in rows:
		amt = round(flt(r.amount or 0), 2)
		d_from = add_days(r.tx_date, -window)
		d_to = add_days(r.tx_date, window)
		eff = (r.orig_tx_type or r.tx_type or "Expense").strip()
		# Pending outflow matches an existing JE that CREDITED another account; inflow matches DEBIT
		opp_col = "credit_in_account_currency" if eff == "Expense" else "debit_in_account_currency"
		hits = frappe.db.sql(
			f"""SELECT je.name, je.posting_date, je.user_remark, jea.account
			    FROM `tabJournal Entry` je
			    INNER JOIN `tabJournal Entry Account` jea ON jea.parent = je.name
			    WHERE je.company = %s AND je.docstatus = 1
			      AND je.posting_date BETWEEN %s AND %s
			      AND jea.account != %s
			      AND ABS(jea.{opp_col} - %s) < 0.01
			    LIMIT 1""",
			(company, d_from, d_to, r.target_account, amt),
			as_dict=True,
		)
		if hits:
			h = hits[0]
			matches.append(
				{
					"row_name": r.name,
					"log_name": r.log_name,
					"tx_date": str(r.tx_date or ""),
					"tx_type": eff,
					"amount": amt,
					"target_account": r.target_account,
					"narration": (r.narration or "")[:80],
					"je_name": h.name,
					"je_date": str(h.posting_date or ""),
					"je_account": h.account,
					"je_remark": (h.user_remark or "")[:80],
				}
			)
	return {"ok": True, "can_write": can_write, "matches": matches}
