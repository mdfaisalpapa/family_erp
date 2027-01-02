# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Holdings snapshot sync handler for `Statement Email Rule` (`cams_cas`, `groww_tchs`, `dp_holding`).

Unlike bank/CC statement rules, holdings statements are point-in-time portfolio snapshots.
This module upserts `family_holdings::<company>` by `(holder, isin)`, never wipes existing
`cost_basis` or overwrites newer `updated_on` snapshots, and when `rule.auto_import` is on,
optionally posts a single revaluation delta JE per linked investment account against
`Investment Revaluation`.
"""

import re
import uuid

import frappe
from frappe.utils import flt, today

HOLDINGS_PARSER_KEYS = ("cams_cas", "groww_tchs", "dp_holding")


def is_holdings_rule(rule):
	pkey = str(getattr(rule, "parser_key", "") or "").strip().lower()
	return pkey in HOLDINGS_PARSER_KEYS


def _parse_account_map(raw):
	out = {}
	for line in str(raw or "").splitlines():
		ln = line.strip()
		if not ln or ln.startswith("#") or "=" not in ln:
			continue
		k, v = ln.split("=", 1)
		key = k.strip().lower()
		val = v.split("|", 1)[0].strip()
		if key and val:
			out[key] = val
	return out


def _password_candidates(rule):
	cands = [""]
	raw = None
	if hasattr(rule, "get_password"):
		try:
			raw = rule.get_password("pdf_password")
		except Exception:
			raw = None
	elif isinstance(rule, dict):
		raw = rule.get("pdf_password")
	if raw:
		full_pw = str(raw).strip()
		if full_pw:
			for v in (full_pw, full_pw.upper(), full_pw.lower()):
				if v not in cands:
					cands.append(v)
		for tok in full_pw.replace("\n", ",").split(","):
			t = tok.strip()
			if t:
				for v in (t, t.upper(), t.lower()):
					if v not in cands:
						cands.append(v)
	return cands


def _infer_holder(rule, parsed_name="", mapping=None):
	if mapping and mapping.get("holder"):
		return mapping["holder"].strip()
	rname = str(getattr(rule, "rule_name", None) or getattr(rule, "name", "") or "").strip()
	m_paren = re.search(r"\(([^)]+)\)", rname)
	if m_paren and "default" not in m_paren.group(1).lower():
		return m_paren.group(1).strip()
	for pref in ("Groww ", "CAMS ", "KFintech ", "Reliance Money "):
		if rname.lower().startswith(pref.lower()):
			rest = rname[len(pref):].strip()
			if rest and rest.lower() not in ("cas", "dp holding"):
				return rest.split()[0]
	pname = str(parsed_name or "").strip()
	if pname:
		# Avoid generic salutations
		parts = [p for p in pname.split() if p.upper() not in ("MR", "MR.", "MS", "MS.", "MRS", "MRS.", "MD", "MD.")]
		if parts:
			return parts[0].title()
	return ""


def _resolve_linked_account(rule, mapping, mode="", registrar="", holder="", asset_class=""):
	mode_l = str(mode or "").strip().lower()
	reg_l = str(registrar or "").strip().lower()
	holder_l = str(holder or "").strip().lower()
	cls_l = str(asset_class or "").strip().lower()
	for k in (
		f"{holder_l}:{mode_l}" if holder_l and mode_l else "",
		f"{holder_l}:{cls_l}" if holder_l and cls_l else "",
		f"{holder_l}:default" if holder_l else "",
		mode_l,
		reg_l,
		cls_l,
		"default",
	):
		if k and mapping.get(k):
			return mapping[k]
	return (getattr(rule, "target_account", None) or "").strip()


def _find_revaluation_account(company):
	for name_hint in ("Investment Revaluation", "Unrealized Investment Gains"):
		found = frappe.db.get_value(
			"Account",
			{"company": company, "account_name": name_hint, "is_group": 0, "disabled": 0, "root_type": "Equity"},
			"name",
		)
		if found:
			return found
	return None


def upsert_holdings_snapshot(
	company,
	rows,
	holder,
	as_on_date,
	default_institution="",
	linked_account_fn=None,
	source_label="Statement Email Rule",
):
	"""Upsert holdings rows into `family_holdings::<company>` by `(holder, isin)`.

	Preserves existing `cost_basis` when incoming cost is missing/zero, and skips
	overwriting value/units if the existing holding already has a newer `updated_on`.
	"""
	from family_erp.api.portal_common import locked_update_default_json

	snap_dt = str(as_on_date or "")[:10]
	holder_clean = str(holder or "").strip()
	stats = {"added": 0, "updated": 0, "skipped_stale": 0, "touched_accounts": set()}

	# Aggregate incoming rows by (isin, linked) so multi-folio / multi-mode entries sum cleanly
	agg_rows = {}
	for r in rows or []:
		isin = str(r.get("isin") or "").strip().upper()
		if not isin:
			continue
		units = round(max(0.0, flt(r.get("units"))), 4)
		nav = round(max(0.0, flt(r.get("last_nav") if r.get("last_nav") is not None else (r.get("nav") if r.get("nav") is not None else r.get("rate")))), 4)
		cost = round(max(0.0, flt(r.get("cost_basis"))), 2)
		mval = round(max(0.0, flt(r.get("current_value") if r.get("current_value") is not None else r.get("market_value"))), 2)
		linked = linked_account_fn(r) if callable(linked_account_fn) else str(r.get("linked_account") or "").strip()
		gkey = (isin, linked)
		if gkey not in agg_rows:
			agg_rows[gkey] = {
				"isin": isin,
				"name": str(r.get("name") or r.get("scheme_name") or isin).strip()[:80],
				"asset_class": str(r.get("asset_class") or ("Mutual Fund" if isin.startswith("INF") else "Stocks")).strip(),
				"units": units,
				"last_nav": nav,
				"cost_basis": cost,
				"current_value": mval,
				"institution": str(r.get("institution") or default_institution or "").strip()[:60],
				"linked_account": linked,
			}
		else:
			a = agg_rows[gkey]
			a["units"] = round(a["units"] + units, 4)
			a["cost_basis"] = round(a["cost_basis"] + cost, 2)
			a["current_value"] = round(a["current_value"] + mval, 2)
			if a["units"] > 0 and a["current_value"] > 0:
				a["last_nav"] = round(a["current_value"] / a["units"], 4)
			elif nav > 0:
				a["last_nav"] = nav

	def _updater(cur):
		items = cur if isinstance(cur, list) else []
		for _gkey, ar in agg_rows.items():
			isin = ar["isin"]
			nm = ar["name"]
			asset_class = ar["asset_class"]
			units = ar["units"]
			nav = ar["last_nav"]
			cost = ar["cost_basis"]
			mval = ar["current_value"]
			inst = ar["institution"]
			linked = ar["linked_account"]

			# Never match another member's holding when holder_clean is empty
			existing = next(
				(
					h for h in items
					if isinstance(h, dict)
					and str(h.get("isin") or "").strip().upper() == isin
					and str(h.get("holder") or "").strip().lower() == holder_clean.lower()
					and (not linked or not h.get("linked_account") or str(h.get("linked_account")).strip() == linked)
				),
				None,
			)
			if existing:
				ex_dt = str(existing.get("updated_on") or "")[:10]
				if ex_dt and (not snap_dt or snap_dt < ex_dt):
					if cost > 0 and flt(existing.get("cost_basis")) <= 0:
						existing["cost_basis"] = cost
					stats["skipped_stale"] += 1
					continue
				existing["units"] = units
				if nav > 0:
					existing["last_nav"] = nav
				if mval > 0 or units == 0:
					existing["current_value"] = mval
				if cost > 0:
					existing["cost_basis"] = cost
				if snap_dt:
					existing["updated_on"] = snap_dt
				if holder_clean and not existing.get("holder"):
					existing["holder"] = holder_clean
				if inst and not existing.get("institution"):
					existing["institution"] = inst
				if linked and not existing.get("linked_account"):
					existing["linked_account"] = linked
				if existing.get("linked_account"):
					stats["touched_accounts"].add(existing["linked_account"])
				stats["updated"] += 1
			else:
				new_entry = {
					"id": uuid.uuid4().hex[:10],
					"name": nm,
					"asset_class": asset_class,
					"holder": holder_clean,
					"institution": inst,
					"cost_basis": cost,
					"current_value": mval,
					"updated_on": snap_dt,
					"notes": f"Auto-synced from {source_label}",
					"scheme_code": "",
					"ticker": "",
					"linked_account": linked,
					"isin": isin,
					"last_nav": nav,
					"units": units,
				}
				items.append(new_entry)
				if linked:
					stats["touched_accounts"].add(linked)
				stats["added"] += 1
		return items

	final_items = locked_update_default_json(f"family_holdings::{company}", _updater, default=list)
	stats["touched_accounts"] = sorted(stats["touched_accounts"])
	stats["holdings"] = final_items
	return stats


def _post_revaluation_delta_jes(company, touched_accounts, holdings, posting_date, source_label):
	reval_acct = _find_revaluation_account(company)
	if not reval_acct:
		return []
	posted = []
	for acct in touched_accounts:
		if not frappe.db.exists("Account", {"name": acct, "company": company, "is_group": 0, "disabled": 0, "root_type": "Asset"}):
			continue
		target_total = round(
			sum(flt(h.get("current_value")) for h in holdings if isinstance(h, dict) and str(h.get("linked_account") or "").strip() == acct),
			2,
		)
		cur_bal = flt(
			frappe.db.sql(
				"""SELECT COALESCE(SUM(debit - credit), 0)
				   FROM `tabGL Entry`
				   WHERE company = %s AND account = %s AND is_cancelled = 0""",
				(company, acct),
			)[0][0],
			2,
		)
		if target_total <= 0 and cur_bal <= 0:
			continue
		delta = flt(target_total - cur_bal, 2)
		if abs(delta) < 1.0:
			continue
		je = frappe.new_doc("Journal Entry")
		je.voucher_type = "Journal Entry"
		je.company = company
		je.posting_date = str(posting_date or today())[:10]
		je.user_remark = f"Auto-revaluation from {source_label}: {acct} ({cur_bal:.2f} -> {target_total:.2f})"
		amt = abs(delta)
		if delta > 0:
			je.append("accounts", {"account": acct, "debit_in_account_currency": amt, "credit_in_account_currency": 0})
			je.append("accounts", {"account": reval_acct, "debit_in_account_currency": 0, "credit_in_account_currency": amt})
		else:
			je.append("accounts", {"account": acct, "debit_in_account_currency": 0, "credit_in_account_currency": amt})
			je.append("accounts", {"account": reval_acct, "debit_in_account_currency": amt, "credit_in_account_currency": 0})
		je.flags.ignore_permissions = True
		je.insert()
		je.submit()
		posted.append((je.name, acct, delta))
	return posted


def _parse_payload(pkey, raw_bytes, passwords):
	from family_erp.tasks.parsers.cams import parse_cams_cas_pdf
	from family_erp.tasks.parsers.dp_holding import parse_dp_holding_pdf
	from family_erp.tasks.parsers.groww import parse_groww_tchs_pdf

	parser_fn = {
		"cams_cas": parse_cams_cas_pdf,
		"groww_tchs": parse_groww_tchs_pdf,
		"dp_holding": parse_dp_holding_pdf,
	}.get(pkey)
	if not parser_fn:
		return None
	last_err = None
	for pw in passwords:
		try:
			res = parser_fn(raw_bytes, password=pw or None)
			if res and (res.get("schemes") or res.get("holdings")):
				return res
		except Exception as exc:
			last_err = exc
			continue
	if last_err:
		raise ValueError(f"Could not decrypt/parse {pkey} PDF: {last_err}")
	return None


def sync_holdings_statement_log(log_doc, rule):
	"""Parse a holdings snapshot PDF on `log_doc` using `rule` and sync into `family_holdings::<company>`."""
	from family_erp.tasks.email_statements import _resolve_file_bytes

	pkey = str(getattr(rule, "parser_key", "") or "").strip().lower()
	mapping = _parse_account_map(getattr(rule, "account_mappings", ""))
	pw_cands = _password_candidates(rule)

	if getattr(log_doc, "status", "") == "Imported":
		return {"ok": True, "skipped_already_imported": True}

	try:
		raw_bytes, fname = _resolve_file_bytes(log_doc.attachment_file)
		parsed = _parse_payload(pkey, raw_bytes, pw_cands)
		if not parsed:
			raise ValueError(f"File '{fname}' did not match {pkey} holdings format.")

		if pkey == "cams_cas":
			raw_rows = [
				{
					"isin": s.get("isin"),
					"name": s.get("name"),
					"asset_class": "Mutual Fund",
					"units": s.get("units"),
					"last_nav": s.get("nav"),
					"cost_basis": s.get("cost_basis"),
					"current_value": s.get("market_value"),
					"institution": "Groww" if str(s.get("mode") or "").lower() == "demat" else ("KFintech" if "KFIN" in str(s.get("registrar") or "").upper() else "CAMS"),
					"mode": s.get("mode") or "",
					"registrar": s.get("registrar") or "",
				}
				for s in (parsed.get("schemes") or [])
			]
			as_on = parsed.get("period_to") or today()
			parsed_name = ""
			default_inst = "CAMS"
		elif pkey == "groww_tchs":
			raw_rows = [
				{
					"isin": h.get("isin"),
					"name": h.get("name"),
					"asset_class": h.get("asset_class"),
					"units": h.get("units"),
					"last_nav": h.get("rate"),
					"current_value": h.get("current_value"),
					"institution": "Groww",
					"mode": "Demat",
				}
				for h in (parsed.get("holdings") or [])
			]
			as_on = parsed.get("as_on_date") or today()
			parsed_name = parsed.get("holder_name") or ""
			default_inst = "Groww"
		else:  # dp_holding
			raw_rows = [
				{
					"isin": h.get("isin"),
					"name": h.get("name"),
					"asset_class": h.get("asset_class"),
					"units": h.get("units"),
					"last_nav": h.get("rate"),
					"current_value": h.get("current_value"),
					"institution": "Reliance Money",
					"mode": "Demat",
				}
				for h in (parsed.get("holdings") or [])
			]
			as_on = parsed.get("as_on_date") or today()
			parsed_name = parsed.get("holder_name") or ""
			default_inst = "Reliance Money"

		holder = _infer_holder(rule, parsed_name=parsed_name, mapping=mapping)
		frappe.db.savepoint("holdings_sync")
		stats = upsert_holdings_snapshot(
			company=log_doc.company,
			rows=raw_rows,
			holder=holder,
			as_on_date=as_on,
			default_institution=default_inst,
			linked_account_fn=lambda r: _resolve_linked_account(
				rule,
				mapping,
				mode=r.get("mode", ""),
				registrar=r.get("registrar", ""),
				holder=holder,
				asset_class=r.get("asset_class", ""),
			),
			source_label=f"{rule.name} ({fname})",
		)

		reval_jes = []
		if getattr(rule, "auto_import", 0) and stats["touched_accounts"]:
			reval_jes = _post_revaluation_delta_jes(
				company=log_doc.company,
				touched_accounts=stats["touched_accounts"],
				holdings=stats["holdings"],
				posting_date=as_on,
				source_label=rule.name,
			)

		log_doc.rows_parsed = len(raw_rows)
		log_doc.rows_imported = stats["added"] + stats["updated"]
		log_doc.rows_skipped = stats["skipped_stale"]
		log_doc.status = "Imported" if getattr(rule, "auto_import", 0) else "Parsed"
		summary = f"Holdings sync ({holder or 'Unknown'}, as on {as_on}): +{stats['added']} added, {stats['updated']} updated, {stats['skipped_stale']} stale skipped"
		if reval_jes:
			summary += "; Reval JEs: " + ", ".join(f"{jn} ({d:+,.2f})" for jn, _a, d in reval_jes)
		log_doc.error_log = summary[:1000]
		log_doc.save(ignore_permissions=True)
		return {
			"ok": True,
			"added": stats["added"],
			"updated": stats["updated"],
			"skipped_stale": stats["skipped_stale"],
			"reval_jes": reval_jes,
		}
	except Exception as exc:
		frappe.db.rollback(save_point="holdings_sync")
		log_doc.status = "Failed"
		log_doc.error_log = str(exc)[:1000]
		log_doc.save(ignore_permissions=True)
		frappe.log_error(title=f"Holdings sync failed: {log_doc.name}", message=str(exc))
		return {"ok": False, "error": str(exc)[:300]}
