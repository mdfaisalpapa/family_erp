# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.utils import flt

from family_erp.api.portal_common import resolve_portal_company as _resolve_portal_company


@frappe.whitelist()
def download_tneb_userscript():
	"""Serve the TNEB Tampermonkey userscript configured for the current site."""
	import os
	from urllib.parse import urlparse

	script_path = frappe.get_app_path("family_erp", "scripts", "tneb_sync.user.js")
	if not os.path.exists(script_path):
		frappe.throw(_("TNEB userscript file not found."), frappe.DoesNotExistError)

	with open(script_path, "r", encoding="utf-8") as f:
		content = f.read()

	site_url = frappe.utils.get_url().rstrip("/")
	site_host = urlparse(site_url).hostname or "family.local"
	content = (
		content.replace("http://family.local:8000", site_url)
		.replace("// @namespace    http://family.local/", f"// @namespace    {site_url}/")
	)
	if f"// @connect      {site_host}" not in content:
		content = content.replace(
			"// @connect      family.local",
			f"// @connect      family.local\n// @connect      {site_host}",
		)

	frappe.local.response.filename = "tneb_sync.user.js"
	frappe.local.response.filecontent = content.encode("utf-8")
	frappe.local.response.type = "download"


@frappe.whitelist(methods=["POST"])
def ingest_tneb_readings(readings):
	"""Save scraped TNEB bimonthly meter readings into TNEB Meter Reading."""
	from family_erp.setup.permissions import has_cross_company_property_access

	if not has_cross_company_property_access():
		frappe.throw(
			_("Only Property Manager or System Manager can ingest TNEB readings."),
			frappe.PermissionError,
		)

	if isinstance(readings, str):
		try:
			readings = frappe.parse_json(readings)
		except Exception:
			frappe.throw(_("Invalid JSON in readings payload."), frappe.ValidationError)
	if not isinstance(readings, list) or not readings:
		frappe.throw(_("readings must be a non-empty list"))

	eb_services = frappe.get_all(
		"Property EB Service",
		filters={"is_active": 1, "parenttype": "Property"},
		fields=["service_no", "meter_label", "parent"],
		ignore_permissions=True,
	)
	prop_names = list({r.parent for r in eb_services if r.parent})
	prop_map = {}
	if prop_names:
		for p in frappe.get_list(
			"Property",
			filters={"name": ["in", prop_names]},
			fields=["name", "owner_company"],
			limit_page_length=0,
		):
			prop_map[p.name] = p.owner_company

	service_map = {}
	for row in eb_services:
		sn = str(row.service_no or "").strip()
		comp = prop_map.get(row.parent)
		if sn and comp:
			service_map[sn] = {
				"property": row.parent,
				"owner_company": comp,
				"meter_label": row.meter_label or "",
			}

	added = 0
	updated = 0
	skipped = 0
	unmatched = []

	for item in readings:
		if not isinstance(item, dict):
			skipped += 1
			continue
		service_no = str(item.get("service_no") or "").strip()
		raw_assessment_date = str(item.get("assessment_date") or item.get("bill_date") or "").strip()
		if not service_no or not raw_assessment_date:
			skipped += 1
			continue
		try:
			assessment_date = str(frappe.utils.getdate(raw_assessment_date))
		except Exception:
			skipped += 1
			continue

		info = service_map.get(service_no)
		if not info:
			unmatched.append(service_no)
			continue

		amount_to_be_paid = flt(item.get("amount_to_be_paid") or item.get("amount") or 0)
		amount_paid = flt(item.get("amount_paid") or 0)
		receipt_no = str(item.get("receipt_no") or "").strip()
		raw_payment_date = str(item.get("payment_date") or "").strip()
		payment_date = None
		if raw_payment_date:
			try:
				payment_date = str(frappe.utils.getdate(raw_payment_date))
			except Exception:
				payment_date = None
		raw_due = str(item.get("due_date") or "").strip()
		due_date = None
		if raw_due:
			try:
				due_date = str(frappe.utils.getdate(raw_due))
			except Exception:
				due_date = None
		payment_status = "Paid" if (amount_paid > 0 and amount_to_be_paid > 0 and amount_paid >= amount_to_be_paid) else "Unpaid"

		reading_key = f"{service_no}-{assessment_date}"
		existing_name = frappe.db.exists("TNEB Meter Reading", {"reading_key": reading_key})
		if existing_name:
			ex = frappe.db.get_value(
				"TNEB Meter Reading",
				existing_name,
				["amount_paid", "payment_status", "receipt_no", "payment_date", "amount_to_be_paid"],
				as_dict=True,
			)
			updates = {}
			if ex:
				ex_due = flt(ex.amount_to_be_paid)
				ex_paid = flt(ex.amount_paid)
				eff_due = amount_to_be_paid if (amount_to_be_paid > 0 and ex_due <= 0) else (ex_due if amount_to_be_paid == 0 and ex_due > 0 else amount_to_be_paid)
				eff_paid = max(ex_paid, amount_paid) if amount_paid <= 0 else amount_paid
				eff_status = "Paid" if (eff_paid > 0 and eff_due > 0 and eff_paid >= eff_due) else "Unpaid"
				if eff_due != ex_due and amount_to_be_paid > 0:
					updates["amount_to_be_paid"] = eff_due
				if eff_paid != ex_paid:
					updates["amount_paid"] = eff_paid
				if eff_status != (ex.payment_status or ""):
					updates["payment_status"] = eff_status
				if receipt_no and receipt_no != (ex.receipt_no or ""):
					updates["receipt_no"] = receipt_no
				if payment_date and payment_date != (str(ex.payment_date) if ex.payment_date else ""):
					updates["payment_date"] = payment_date
			if updates:
				frappe.db.set_value("TNEB Meter Reading", existing_name, updates)
				updated += 1
			else:
				skipped += 1
			continue

		doc = frappe.get_doc(
			{
				"doctype": "TNEB Meter Reading",
				"reading_key": reading_key,
				"property": info["property"] if info else None,
				"owner_company": info["owner_company"] if info else None,
				"service_no": service_no,
				"meter_label": info["meter_label"] if info else "",
				"consumer_name": str(item.get("consumer_name") or "").strip(),
				"meter_no": str(item.get("meter_no") or "").strip(),
				"assessment_date": assessment_date,
				"reading_status": str(item.get("reading_status") or "").strip(),
				"kwh_reading": flt(item.get("kwh_reading") or 0),
				"kvah_reading": flt(item.get("kvah_reading") or 0),
				"recorded_demand": flt(item.get("recorded_demand") or 0),
				"units_consumed": flt(
					item.get("units_consumed") if item.get("units_consumed") not in (None, "") else (item.get("units") or 0)
				),
				"cc_charges": flt(item.get("cc_charges") or 0),
				"total_charges": flt(item.get("total_charges") or 0),
				"amount_to_be_paid": amount_to_be_paid,
				"due_date": due_date,
				"amount_paid": amount_paid,
				"receipt_no": receipt_no,
				"payment_date": payment_date,
				"payment_status": payment_status,
			}
		)
		try:
			doc.insert()
			added += 1
		except frappe.DuplicateEntryError:
			skipped += 1

	return {
		"ok": True,
		"added": added,
		"updated": updated,
		"skipped": skipped,
		"unmatched_services": list(dict.fromkeys(unmatched)),
	}


@frappe.whitelist()
def get_tneb_readings(limit=500, month=None, company=None):
	"""Return TNEB Meter Readings scoped by role and Frappe User Permissions."""
	from family_erp.setup.permissions import has_cross_company_property_access

	portal_company, _can_write = _resolve_portal_company()
	filters = {}
	if company:
		req_co = str(company).strip()
		if has_cross_company_property_access(company=req_co) or req_co == portal_company:
			filters["owner_company"] = req_co
		else:
			frappe.throw(_("You do not have permission to view TNEB readings for '{0}'.").format(req_co), frappe.PermissionError)
	elif portal_company:
		filters["owner_company"] = portal_company

	if month:
		month = str(month).strip()
		if len(month) == 7 and "-" in month:
			start_date = f"{month}-01"
			try:
				frappe.utils.getdate(start_date)
			except Exception:
				frappe.throw(_("Invalid month format. Expected YYYY-MM."))
			end_date = frappe.utils.get_last_day(start_date)
			filters["assessment_date"] = ["between", [start_date, str(end_date)]]

	rows = frappe.get_list(
		"TNEB Meter Reading",
		filters=filters,
		fields=[
			"name",
			"property",
			"owner_company",
			"service_no",
			"meter_label",
			"consumer_name",
			"assessment_date",
			"kwh_reading",
			"units_consumed",
			"amount_to_be_paid",
			"due_date",
			"amount_paid",
			"payment_status",
			"receipt_no",
		],
		order_by="assessment_date desc, service_no asc",
		limit_page_length=min(max(frappe.utils.cint(limit or 500), 1), 2000),
	)
	return {"ok": True, "company": portal_company, "readings": rows}
