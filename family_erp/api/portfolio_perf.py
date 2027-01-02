# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Portfolio performance metrics: trailing market returns (1D/1M/3M/6M/1Y/3Y) + account-level XIRR.

Pure math helpers (`compute_trailing_returns`, `parse_mfapi_history`, `parse_yahoo_history`)
have zero Frappe DB dependencies so they can be unit-tested directly.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
import urllib.parse
import urllib.request

import frappe
from frappe import _
from frappe.utils import cint, flt, today

from family_erp.api.portal_common import (
	locked_update_default_json as _locked_update_default_json,
	resolve_portal_company as _resolve_portal_company,
)
from family_erp.api.wealth_alerts import compute_xirr

_PERF_CACHE_PREFIX = "family_holdings_perf::"
_HIST_CACHE_PREFIX = "family_holdings_history::"
_LOOKBACKS = (
	("m1_pct", 30, 15),
	("m3_pct", 91, 15),
	("m6_pct", 182, 20),
	("y1_pct", 365, 25),
	("y3_pct", 1095, 35),
)
_NON_CASH_CONTRA_HINTS = (
	"investment revaluation",
	"unrealized investment gains",
	"investment income / expense",
	"dividend income",
	"bank charges",
)


def _to_date(val):
	if isinstance(val, datetime):
		return val.date()
	if isinstance(val, date):
		return val
	s = str(val or "").strip()[:10]
	for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
		try:
			return datetime.strptime(s, fmt).date()
		except ValueError:
			continue
	return None


def parse_mfapi_history(payload):
	"""Parse `https://api.mfapi.in/mf/<code>` JSON into sorted, deduplicated `(date_obj, nav)` tuples."""
	rows = (payload or {}).get("data") or []
	by_dt = {}
	for r in rows:
		dt = _to_date(r.get("date"))
		nv = flt(r.get("nav"))
		if dt and nv > 0:
			by_dt[dt] = nv
	return sorted(by_dt.items(), key=lambda x: x[0])


def parse_yahoo_history(payload):
	"""Parse Yahoo Finance chart JSON into sorted `(date_obj, close)` tuples."""
	res = ((payload or {}).get("chart") or {}).get("result") or []
	if not res:
		return []
	stamps = res[0].get("timestamp") or []
	quote = ((res[0].get("indicators") or {}).get("quote") or [{}])[0]
	closes = quote.get("close") or []
	by_dt = {}
	for ts, px in zip(stamps, closes):
		if px is None:
			continue
		p = flt(px)
		if p <= 0:
			continue
		try:
			dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).date()
		except Exception:
			continue
		by_dt[dt] = p
	return sorted(by_dt.items(), key=lambda x: x[0])


def compute_trailing_returns(series, units=0.0, ref_date=None):
	"""Compute 1D/1M/3M/6M/1Y/3Y trailing returns & 1D P&L from sorted `(date_obj, price)` points."""
	pts = [(d, flt(p)) for d, p in (series or []) if d and flt(p) > 0]
	if not pts:
		return None
	pts.sort(key=lambda x: x[0])
	if ref_date is not None:
		rd = _to_date(ref_date)
		if rd:
			pts = [x for x in pts if x[0] <= rd]
	if not pts:
		return None

	last_dt, last_px = pts[-1]
	prev_px = pts[-2][1] if len(pts) >= 2 else None
	u = max(0.0, flt(units))

	out = {
		"last_date": last_dt.isoformat(),
		"last_price": round(last_px, 4),
		"prev_price": round(prev_px, 4) if prev_px else None,
		"d1_pct": round(((last_px - prev_px) / prev_px) * 100.0, 2) if prev_px else None,
		"d1_val": round((last_px - prev_px) * u, 2) if (prev_px and u > 0) else None,
	}

	for key, days_back, max_gap in _LOOKBACKS:
		target = last_dt - timedelta(days=days_back)
		base = None
		for d, p in reversed(pts):
			if d <= target:
				if (target - d).days <= max_gap:
					base = p
				break
		if base and base > 0:
			pct = ((last_px - base) / base) * 100.0
			out[key] = round(pct, 2)
		else:
			out[key] = None

	if out.get("y3_pct") is not None:
		ratio = 1.0 + (out["y3_pct"] / 100.0)
		out["y3_cagr_pct"] = round(((ratio ** (1.0 / 3.0)) - 1.0) * 100.0, 2) if ratio > 0 else None
	else:
		out["y3_cagr_pct"] = None

	# 200-DMA & 52-week high/low drawdown metrics for advisory screening
	if len(pts) >= 200:
		sma200 = sum(p for _d, p in pts[-200:]) / 200.0
		out["sma_200"] = round(sma200, 4)
		out["below_dma200_pct"] = round(((last_px - sma200) / sma200) * 100.0, 2) if sma200 > 0 else None
	else:
		out["sma_200"] = None
		out["below_dma200_pct"] = None

	cutoff_52w = last_dt - timedelta(days=365)
	win_52w = [p for d, p in pts if d >= cutoff_52w]
	if win_52w:
		hi52 = max(win_52w)
		lo52 = min(win_52w)
		out["high_52w"] = round(hi52, 4)
		out["low_52w"] = round(lo52, 4)
		out["drawdown_52w_pct"] = round(((last_px - hi52) / hi52) * 100.0, 2) if hi52 > 0 else None
		# Annualized 1Y volatility & max peak-to-trough drawdown over last 12 months
		peak = win_52w[0]
		max_dd = 0.0
		rets = []
		for i, px in enumerate(win_52w):
			if px > peak:
				peak = px
			if peak > 0:
				dd_i = ((px - peak) / peak) * 100.0
				if dd_i < max_dd:
					max_dd = dd_i
			if i > 0 and win_52w[i - 1] > 0:
				rets.append((px - win_52w[i - 1]) / win_52w[i - 1])
		out["max_dd_1y_pct"] = round(max_dd, 2)
		if len(rets) >= 20:
			mean_r = sum(rets) / len(rets)
			var_r = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
			out["vol_1y_pct"] = round(math.sqrt(var_r) * math.sqrt(252.0) * 100.0, 2)
		else:
			out["vol_1y_pct"] = None
	else:
		out["high_52w"] = None
		out["low_52w"] = None
		out["drawdown_52w_pct"] = None
		out["max_dd_1y_pct"] = None
		out["vol_1y_pct"] = None

	return out


def _fetch_mf_history(scheme_code):
	url = f"https://api.mfapi.in/mf/{urllib.parse.quote(str(scheme_code).strip(), safe='')}"
	last_exc = None
	for _attempt in range(2):
		try:
			req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
			with urllib.request.urlopen(req, timeout=18) as resp:
				payload = json.loads(resp.read().decode("utf-8"))
			return parse_mfapi_history(payload)
		except Exception as exc:
			last_exc = exc
	raise last_exc


def _fetch_stock_history(ticker):
	sym = urllib.parse.quote(str(ticker).strip().upper(), safe=".")
	url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5y&interval=1d"
	req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
	with urllib.request.urlopen(req, timeout=12) as resp:
		payload = json.loads(resp.read().decode("utf-8"))
	return parse_yahoo_history(payload)


def _is_non_cash_contra(account_name):
	low = str(account_name or "").strip().lower()
	return any(hint in low for hint in _NON_CASH_CONTRA_HINTS)


def _compute_account_xirrs(company, holdings):
	"""Compute account-level XIRR % using cash GL flows (excluding revaluation/income/charge JEs)."""
	linked_vals = {}
	for h in holdings or []:
		acct = str(h.get("linked_account") or "").strip()
		if not acct:
			continue
		linked_vals[acct] = round(linked_vals.get(acct, 0.0) + flt(h.get("current_value")), 2)

	if not linked_vals:
		return {}

	today_dt = _to_date(today())
	override_raw = frappe.db.get_default(f"family_account_xirr_flows::{company}") or "{}"
	try:
		override_flows = json.loads(override_raw)
		if not isinstance(override_flows, dict):
			override_flows = {}
	except Exception:
		override_flows = {}
	out = {}
	for acct, mval in sorted(linked_vals.items()):
		if mval <= 0:
			continue
		ext_items = override_flows.get(acct)
		if isinstance(ext_items, list) and ext_items:
			cfs = []
			invested = 0.0
			withdrawn = 0.0
			for f in ext_items:
				if not isinstance(f, dict):
					continue
				dt = _to_date(f.get("date"))
				amt = flt(f.get("amount"))
				if not dt or abs(amt) < 0.01:
					continue
				cfs.append((dt, amt))
				if amt < 0:
					invested += -amt
				else:
					withdrawn += amt
			if cfs:
				start_dt = min(d for d, _ in cfs)
				span_days = (today_dt - start_dt).days
				cfs.append((today_dt, mval))
				xirr_pct = compute_xirr(cfs) if span_days >= 30 else None
				out[acct] = {
					"xirr_pct": xirr_pct,
					"xirr_note": "From imported broker order history",
					"invested": round(invested, 2),
					"withdrawn": round(withdrawn, 2),
					"current_value": mval,
					"start_date": start_dt.isoformat(),
					"span_days": span_days,
				}
				continue
		rows = frappe.db.sql(
			"""SELECT gle.voucher_type, gle.voucher_no, gle.posting_date, gle.debit, gle.credit
			   FROM `tabGL Entry` gle
			   WHERE gle.company = %s AND gle.account = %s AND gle.is_cancelled = 0
			     AND gle.posting_date <= %s
			   ORDER BY gle.posting_date ASC""",
			(company, acct, str(today_dt)),
			as_dict=True,
		)
		if not rows:
			continue

		v_keys = list({(r.voucher_type or "", r.voucher_no) for r in rows if r.voucher_no})
		contras_by_v = {}
		for i in range(0, len(v_keys), 400):
			chunk = v_keys[i : i + 400]
			v_nos = list({vn for _vt, vn in chunk})
			placeholders = ",".join(["%s"] * len(v_nos))
			crows = frappe.db.sql(
				f"""SELECT voucher_type, voucher_no, account
				    FROM `tabGL Entry`
				    WHERE company = %s AND is_cancelled = 0 AND account != %s
				      AND voucher_no IN ({placeholders})""",
				[company, acct] + v_nos,
				as_dict=True,
			)
			for cr in crows:
				contras_by_v.setdefault((cr.voucher_type or "", cr.voucher_no), set()).add(cr.account)

		cfs = []
		invested = 0.0
		withdrawn = 0.0
		for r in rows:
			contras = contras_by_v.get((r.voucher_type or "", r.voucher_no), set())
			# Skip internal revaluation, dividend, realized-gain, and fee JEs
			if contras and all(_is_non_cash_contra(c) for c in contras):
				continue
			net = flt(r.debit) - flt(r.credit)
			if abs(net) < 0.01:
				continue
			dt = _to_date(r.posting_date)
			if not dt:
				continue
			# Investor perspective: debit to investment account = cash outflow (-); credit = inflow (+)
			cfs.append((dt, -net))
			if net > 0:
				invested += net
			else:
				withdrawn += -net

		if not cfs:
			continue
		start_dt = min(d for d, _ in cfs)
		span_days = (today_dt - start_dt).days
		cfs.append((today_dt, mval))
		# Avoid misleading annualized numbers on brand-new accounts (< 30 days)
		xirr_pct = compute_xirr(cfs) if span_days >= 30 else None
		xirr_note = ""
		if xirr_pct is not None and span_days < 450 and abs(xirr_pct) > 60.0:
			xirr_note = "Short GL window (includes opening balance / merged transfer)"
		out[acct] = {
			"xirr_pct": xirr_pct,
			"xirr_note": xirr_note,
			"invested": round(invested, 2),
			"withdrawn": round(withdrawn, 2),
			"current_value": mval,
			"start_date": start_dt.isoformat(),
			"span_days": span_days,
		}
	return out


def _read_holdings(company):
	raw = frappe.db.get_default(f"family_holdings::{company}") or "[]"
	try:
		items = json.loads(raw)
		return items if isinstance(items, list) else []
	except Exception:
		return []


def _cache_key(company):
	return f"{_PERF_CACHE_PREFIX}{company}"


def _build_perf_payload(company, holdings, market_by_key, errors):
	by_holding = {}
	for h in holdings:
		hid = h.get("id")
		if not hid:
			continue
		code = str(h.get("scheme_code") or "").strip()
		ticker = str(h.get("ticker") or "").strip().upper()
		mkey = f"mf:{code}" if code.isdigit() else (f"st:{ticker}" if ticker else "")
		base = dict(market_by_key.get(mkey) or {})
		units = flt(h.get("units"))
		if base.get("last_price") and base.get("prev_price") and units > 0:
			base["d1_val"] = round((flt(base["last_price"]) - flt(base["prev_price"])) * units, 2)
		cost = flt(h.get("cost_basis"))
		mval = flt(h.get("current_value"))
		base["gain_pct"] = round(((mval - cost) / cost) * 100.0, 2) if cost > 0 else None
		xirr_val = None
		if isinstance(h.get("cash_flows"), list) and h.get("cash_flows") and mval > 0:
			h_cfs = []
			for f in h["cash_flows"]:
				if isinstance(f, dict):
					f_dt = _to_date(f.get("date"))
					f_amt = flt(f.get("amount"))
					if f_dt and abs(f_amt) >= 0.01:
						h_cfs.append((f_dt, f_amt))
			if h_cfs:
				t_dt = _to_date(today())
				if (t_dt - min(d for d, _ in h_cfs)).days >= 30:
					h_cfs.append((t_dt, mval))
					xirr_val = compute_xirr(h_cfs)
		elif h.get("purchase_date") and cost > 0 and mval > 0:
			p_dt = _to_date(h.get("purchase_date"))
			t_dt = _to_date(today())
			if p_dt and (t_dt - p_dt).days >= 30:
				xirr_val = compute_xirr([(p_dt, -cost), (t_dt, mval)])
		elif h.get("xirr_pct") is not None:
			xirr_val = round(flt(h.get("xirr_pct")), 2)
		if xirr_val is not None:
			base["xirr_pct"] = xirr_val
		if base:
			by_holding[hid] = base

	account_xirr = _compute_account_xirrs(company, holdings)
	bm_raw = market_by_key.get("bm:^NSEI") or {}
	benchmark = (
		{"symbol": "^NSEI", "name": "Nifty 50", **bm_raw}
		if bm_raw
		else None
	)
	return {
		"ok": True,
		"as_on": str(today()),
		"by_holding": by_holding,
		"benchmark": benchmark,
		"account_xirr": account_xirr,
		"errors": errors[:15],
	}


def get_holdings_performance_for_company(company, force=0, cache_only=False):
	"""Internal company-scoped performance loader (used by API endpoint and weekly digest)."""
	holdings = _read_holdings(company)
	today_str = str(today())
	ckey = _cache_key(company)

	market_by_key = {}
	prev_market = {}
	errors = []
	raw_cache = frappe.db.get_default(ckey) or ""
	if raw_cache:
		try:
			cached = json.loads(raw_cache)
			if isinstance(cached, dict) and isinstance(cached.get("market_by_key"), dict):
				prev_market = cached["market_by_key"]
				if not cint(force) and (cache_only or cached.get("as_on") == today_str):
					market_by_key = dict(prev_market)
					errors = cached.get("errors") or []
		except Exception:
			market_by_key = {}

	if cache_only:
		return _build_perf_payload(company, holdings, market_by_key or prev_market, errors)

	if not market_by_key or "bm:^NSEI" not in market_by_key:
		tasks = {}
		if not market_by_key:
			for h in holdings:
				code = str(h.get("scheme_code") or "").strip()
				ticker = str(h.get("ticker") or "").strip().upper()
				if code and code.isdigit():
					tasks[f"mf:{code}"] = ("mf", code, h.get("name") or code)
				elif ticker and re.fullmatch(r"[A-Z0-9._\-]{1,24}", ticker):
					tasks[f"st:{ticker}"] = ("st", ticker, h.get("name") or ticker)
		if "bm:^NSEI" not in market_by_key:
			tasks["bm:^NSEI"] = ("st", "^NSEI", "Nifty 50")

		def _worker(mkey, kind, sym):
			series = _fetch_mf_history(sym) if kind == "mf" else _fetch_stock_history(sym)
			return mkey, compute_trailing_returns(series)

		if tasks:
			with ThreadPoolExecutor(max_workers=4) as pool:
				futs = {
					pool.submit(_worker, mkey, kind, sym): (mkey, lbl)
					for mkey, (kind, sym, lbl) in tasks.items()
				}
				for fut in as_completed(futs):
					mkey, lbl = futs[fut]
					try:
						_k, stats = fut.result()
						if stats:
							market_by_key[mkey] = stats
					except Exception as exc:
						if mkey in prev_market:
							market_by_key[mkey] = prev_market[mkey]
						errors.append(f"{lbl}: {exc}")

		frappe.db.set_default(
			ckey,
			json.dumps({"as_on": today_str, "market_by_key": market_by_key, "errors": errors[:15]}),
		)
		frappe.db.commit()

	return _build_perf_payload(company, holdings, market_by_key, errors)


@frappe.whitelist()
def get_holdings_performance(force=0):
	"""Return cached daily trailing returns (1D/1M/3M/6M/1Y/3Y) + live Gain% & Account XIRR."""
	company, can_write = _resolve_portal_company()
	if cint(force) and not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	return get_holdings_performance_for_company(company, force=cint(force), cache_only=(not can_write))


@frappe.whitelist(methods=["POST"])
def refresh_holdings_performance():
	"""Force-refresh daily performance cache (1D/1M/3M/6M/1Y/3Y + Account XIRR)."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	res = get_holdings_performance_for_company(company, force=1)
	try:
		bm_px = ((res.get("benchmark") or {}).get("last_price"))
		record_holdings_snapshot(company, _read_holdings(company), nifty_close=bm_px)
	except Exception:
		pass
	return res


def record_holdings_snapshot(company, holdings, nifty_close=None, snap_date=None):
	"""Append or update today's portfolio snapshot inside `family_holdings_history::<company>`."""
	dt_s = str(snap_date or today())[:10]
	total = 0.0
	by_holder = {}
	for h in holdings or []:
		if not isinstance(h, dict):
			continue
		val = flt(h.get("current_value"))
		total += val
		hr = str(h.get("holder") or "Other").strip() or "Other"
		by_holder[hr] = round(by_holder.get(hr, 0.0) + val, 2)
	entry = {
		"date": dt_s,
		"total": round(total, 2),
		"by_holder": by_holder,
		"nifty_close": round(flt(nifty_close), 2) if flt(nifty_close) > 0 else None,
	}

	def _upd(cur):
		rows = [r for r in (cur if isinstance(cur, list) else []) if isinstance(r, dict) and r.get("date")]
		rows = [r for r in rows if r.get("date") != dt_s]
		rows.append(entry)
		rows.sort(key=lambda r: r["date"])
		return rows[-1100:]

	return _locked_update_default_json(f"{_HIST_CACHE_PREFIX}{company}", _upd, default=[])


@frappe.whitelist()
def get_holdings_history(holder=""):
	"""Return saved portfolio history snapshots + Nifty 50 1Y indexed comparison series."""
	company, _can_write = _resolve_portal_company()
	raw = frappe.db.get_default(f"{_HIST_CACHE_PREFIX}{company}") or "[]"
	try:
		snaps = json.loads(raw)
		if not isinstance(snaps, list):
			snaps = []
	except Exception:
		snaps = []

	holdings = _read_holdings(company)
	if not snaps and holdings:
		# Seed today's point immediately so chart always has a baseline
		raw_perf = frappe.db.get_default(_cache_key(company)) or "{}"
		try:
			bm_px = (((json.loads(raw_perf) or {}).get("market_by_key") or {}).get("bm:^NSEI") or {}).get("last_price")
		except Exception:
			bm_px = None
		snaps = record_holdings_snapshot(company, holdings, nifty_close=bm_px)
		frappe.db.commit()

	h_filter = str(holder or "").strip()
	points = []
	for s in snaps:
		if not isinstance(s, dict) or not s.get("date"):
			continue
		if h_filter:
			v = flt((s.get("by_holder") or {}).get(h_filter))
		else:
			v = flt(s.get("total"))
		points.append({"date": s["date"], "value": round(v, 2), "nifty_close": s.get("nifty_close")})

	# Also include 1Y Nifty 50 normalized series (base=100) from live/cached chart
	nifty_1y = []
	try:
		raw_n = frappe.db.get_default("family_nifty50_1y_cache") or ""
		today_s = str(today())
		if raw_n:
			cn = json.loads(raw_n)
			if isinstance(cn, dict) and cn.get("as_on") == today_s and isinstance(cn.get("series"), list):
				nifty_1y = cn["series"]
		if not nifty_1y:
			series = _fetch_stock_history("^NSEI")
			cutoff = _to_date(today_s) - timedelta(days=365)
			sub = [(d.isoformat(), round(p, 2)) for d, p in series if d >= cutoff]
			# Sample weekly (~52 pts) to keep payload light
			nifty_1y = sub[::5] + ([sub[-1]] if sub and (len(sub) - 1) % 5 != 0 else [])
			frappe.db.set_default("family_nifty50_1y_cache", json.dumps({"as_on": today_s, "series": nifty_1y}))
			frappe.db.commit()
	except Exception:
		nifty_1y = []

	return {
		"ok": True,
		"points": points,
		"nifty_1y": nifty_1y,
	}


def run_daily_holdings_refresh():
	"""Daily scheduler task: refresh live NAV/stock prices, trailing returns, and save daily snapshot."""
	from family_erp.api.tier2 import _run_refresh_mf_navs

	rows = frappe.db.sql(
		"""SELECT defkey FROM `tabDefaultValue`
		   WHERE parent = '__default' AND defkey LIKE 'family_holdings::%%'"""
	)
	for (defkey,) in rows:
		company = str(defkey).split("::", 1)[1] if "::" in str(defkey) else ""
		if not company:
			continue
		try:
			_run_refresh_mf_navs(company)
		except Exception:
			frappe.logger("family_erp").warning(f"Daily NAV refresh failed for {company}: {frappe.get_traceback()}")
		try:
			holdings = _read_holdings(company)
			if not holdings:
				continue
			# Temporarily compute performance for this company directly without request user
			today_str = str(today())
			ckey = _cache_key(company)
			raw_cache = frappe.db.get_default(ckey) or ""
			prev_market = {}
			if raw_cache:
				try:
					prev_market = (json.loads(raw_cache) or {}).get("market_by_key") or {}
				except Exception:
					prev_market = {}
			tasks = {"bm:^NSEI": ("st", "^NSEI", "Nifty 50")}
			for h in holdings:
				code = str(h.get("scheme_code") or "").strip()
				ticker = str(h.get("ticker") or "").strip().upper()
				if code and code.isdigit():
					tasks[f"mf:{code}"] = ("mf", code, h.get("name") or code)
				elif ticker and re.fullmatch(r"[A-Z0-9._\-]{1,24}", ticker):
					tasks[f"st:{ticker}"] = ("st", ticker, h.get("name") or ticker)
			market_by_key = {}
			errors = []
			with ThreadPoolExecutor(max_workers=4) as pool:
				futs = {
					pool.submit(lambda k, kd, s: (k, compute_trailing_returns(_fetch_mf_history(s) if kd == "mf" else _fetch_stock_history(s))), mkey, kind, sym): (mkey, lbl)
					for mkey, (kind, sym, lbl) in tasks.items()
				}
				for fut in as_completed(futs):
					mkey, lbl = futs[fut]
					try:
						_k, stats = fut.result()
						if stats:
							market_by_key[mkey] = stats
					except Exception as exc:
						if mkey in prev_market:
							market_by_key[mkey] = prev_market[mkey]
						errors.append(f"{lbl}: {exc}")
			frappe.db.set_default(ckey, json.dumps({"as_on": today_str, "market_by_key": market_by_key, "errors": errors[:15]}))
			bm_px = (market_by_key.get("bm:^NSEI") or {}).get("last_price")
			record_holdings_snapshot(company, holdings, nifty_close=bm_px, snap_date=today_str)
			frappe.db.commit()
		except Exception:
			frappe.logger("family_erp").warning(f"Daily perf refresh failed for {company}: {frappe.get_traceback()}")


# ---------- Allocation Targets & Rebalance Calculator ----------
DEFAULT_ALLOCATION_TARGETS = {
	"Equity": 60.0,
	"Debt & Arbitrage": 35.0,
	"Gold": 5.0,
}


def classify_rebalance_bucket(holding):
	"""Classify a holding into Equity / Debt & Arbitrage / Gold / Other."""
	cls = str((holding or {}).get("asset_class") or "").strip().lower()
	nm = str((holding or {}).get("name") or "").strip().lower()
	if "gold" in cls or "sgb" in cls or "gold" in nm or "g etf" in nm:
		return "Gold"
	if cls in ("fixed deposit (fd)", "ppf / epf", "nps"):
		return "Debt & Arbitrage"
	if cls == "mutual fund" and any(
		k in nm for k in ("arbitrage", "arbfd", "ar f", "liquid", "overnight", "short term", "stf", "sdf", "debt", "gilt", "money market", "ultra short", "low duration")
	):
		return "Debt & Arbitrage"
	if cls in ("stocks", "mutual fund"):
		return "Equity"
	return "Other"


def compute_rebalance_plan(holdings, targets=None):
	"""Pure helper returning current vs target weights and ₹ Buy/Trim deltas per bucket."""
	tgt_raw = targets if isinstance(targets, dict) else DEFAULT_ALLOCATION_TARGETS
	tgt = {
		"Equity": max(0.0, flt(tgt_raw.get("Equity", DEFAULT_ALLOCATION_TARGETS["Equity"]))),
		"Debt & Arbitrage": max(0.0, flt(tgt_raw.get("Debt & Arbitrage", DEFAULT_ALLOCATION_TARGETS["Debt & Arbitrage"]))),
		"Gold": max(0.0, flt(tgt_raw.get("Gold", DEFAULT_ALLOCATION_TARGETS["Gold"]))),
	}
	tot_pct = sum(tgt.values()) or 100.0
	if abs(tot_pct - 100.0) > 0.01:
		tgt = {k: round((v / tot_pct) * 100.0, 2) for k, v in tgt.items()}

	buckets = {"Equity": 0.0, "Debt & Arbitrage": 0.0, "Gold": 0.0}
	other_val = 0.0
	for h in holdings or []:
		if not isinstance(h, dict):
			continue
		val = flt(h.get("current_value"))
		if val <= 0:
			continue
		b = classify_rebalance_bucket(h)
		if b in buckets:
			buckets[b] += val
		else:
			other_val += val

	total = sum(buckets.values())
	rows = []
	for k in ("Equity", "Debt & Arbitrage", "Gold"):
		cur_val = round(buckets[k], 2)
		cur_pct = round((cur_val / total) * 100.0, 1) if total > 0 else 0.0
		t_pct = round(tgt[k], 1)
		t_val = round(total * (tgt[k] / 100.0), 2)
		delta = round(t_val - cur_val, 2)
		rows.append({
			"bucket": k,
			"current_value": cur_val,
			"current_pct": cur_pct,
			"target_pct": t_pct,
			"target_value": t_val,
			"delta": delta,  # + = Buy, - = Trim
		})
	return {"total_value": round(total, 2), "other_value": round(other_val, 2), "targets": tgt, "rows": rows}


@frappe.whitelist()
def get_allocation_targets():
	company, can_write = _resolve_portal_company()
	raw = frappe.db.get_default(f"family_alloc_targets::{company}") or "{}"
	try:
		saved = json.loads(raw)
		if not isinstance(saved, dict) or not saved:
			saved = dict(DEFAULT_ALLOCATION_TARGETS)
	except Exception:
		saved = dict(DEFAULT_ALLOCATION_TARGETS)
	holdings = _read_holdings(company)
	return {"ok": True, "can_write": can_write, **compute_rebalance_plan(holdings, saved)}


@frappe.whitelist(methods=["POST"])
def save_allocation_targets(targets_json):
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	raw = json.loads(targets_json) if isinstance(targets_json, str) else (targets_json or {})
	holdings = _read_holdings(company)
	plan = compute_rebalance_plan(holdings, raw)
	frappe.db.set_default(f"family_alloc_targets::{company}", json.dumps(plan["targets"]))
	return {"ok": True, **plan}


# ---------- Dividend Summary ----------
@frappe.whitelist()
def get_dividend_summary():
	company, _can_write = _resolve_portal_company()
	div_accts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "root_type": "Income", "account_name": ["like", "%Dividend%"]},
		pluck="name",
	)
	if not div_accts:
		return {"ok": True, "total_12m": 0.0, "total_all": 0.0, "recent": [], "accounts": []}
	placeholders = ",".join(["%s"] * len(div_accts))
	cutoff_12m = str(_to_date(today()) - timedelta(days=365))
	rows = frappe.db.sql(
		f"""SELECT posting_date, voucher_no, ROUND(credit - debit, 2) AS amt, remarks
		    FROM `tabGL Entry`
		    WHERE company = %s AND is_cancelled = 0 AND account IN ({placeholders})
		    ORDER BY posting_date DESC
		    LIMIT 50""",
		[company] + div_accts,
		as_dict=True,
	)
	tot_all = round(
		flt(
			frappe.db.sql(
				f"""SELECT COALESCE(SUM(credit - debit), 0) FROM `tabGL Entry`
				    WHERE company = %s AND is_cancelled = 0 AND account IN ({placeholders})""",
				[company] + div_accts,
			)[0][0]
		),
		2,
	)
	tot_12m = round(
		flt(
			frappe.db.sql(
				f"""SELECT COALESCE(SUM(credit - debit), 0) FROM `tabGL Entry`
				    WHERE company = %s AND is_cancelled = 0 AND account IN ({placeholders})
				      AND posting_date >= %s""",
				[company] + div_accts + [cutoff_12m],
			)[0][0]
		),
		2,
	)
	recent = [
		{"date": str(r.posting_date), "voucher_no": r.voucher_no, "amount": flt(r.amt), "remarks": str(r.remarks or "")[:90]}
		for r in rows[:10]
		if flt(r.amt) > 0
	]
	return {"ok": True, "total_12m": tot_12m, "total_all": tot_all, "recent": recent, "accounts": div_accts}


# ---------- Stock Cost-Basis CSV Importer ----------
def parse_cost_basis_rows(csv_text):
	"""Pure CSV parser returning rows `{isin, symbol, cost_basis, avg_price, units}`."""
	import csv
	import io

	txt = str(csv_text or "").lstrip("\ufeff").strip()
	if not txt:
		return []
	reader = csv.DictReader(io.StringIO(txt))
	out = []
	for raw in reader:
		norm = {str(k or "").lstrip("\ufeff").strip().lower(): str(v or "").strip() for k, v in (raw or {}).items()}
		isin = (norm.get("isin") or norm.get("isin code") or "").upper()
		sym = norm.get("symbol") or norm.get("ticker") or norm.get("stock") or norm.get("scrip") or norm.get("name") or norm.get("stock name") or ""
		raw_cost = norm.get("cost_basis") or norm.get("cost basis") or norm.get("buy value") or norm.get("invested") or norm.get("invested value") or norm.get("total cost") or ""
		raw_avg = norm.get("avg_price") or norm.get("avg price") or norm.get("buy avg") or norm.get("average price") or norm.get("average cost") or ""
		raw_qty = norm.get("units") or norm.get("qty") or norm.get("quantity") or ""

		def _clean_num(s):
			cleaned = str(s or "").replace(",", "")
			m = re.search(r"-?\d+(?:\.\d+)?", cleaned)
			return flt(m.group(0)) if m else 0.0

		cost = _clean_num(raw_cost)
		avg = _clean_num(raw_avg)
		qty = _clean_num(raw_qty)
		if cost <= 0 and avg > 0 and qty > 0:
			cost = round(avg * qty, 2)
		if (isin or sym) and (cost > 0 or avg > 0):
			out.append({"isin": isin, "symbol": sym, "cost_basis": round(max(0.0, cost), 2), "avg_price": round(max(0.0, avg), 4), "units": round(max(0.0, qty), 4)})
	return out


@frappe.whitelist(methods=["POST"])
def import_stock_cost_basis(csv_text, holder=""):
	"""Update `cost_basis` on existing holdings matching CSV rows by ISIN, exact ticker, or exact name."""
	company, can_write = _resolve_portal_company()
	if not can_write:
		frappe.throw(_("You do not have write permission on this portal."), frappe.PermissionError)
	rows = parse_cost_basis_rows(csv_text)
	if not rows:
		frappe.throw(_("No valid rows found. Include ISIN/Symbol plus Buy Value or Avg Price + Qty."))
	h_filter = str(holder or "").strip().lower()
	matched = 0
	unmatched = []

	def _upd(cur):
		nonlocal matched
		items = cur if isinstance(cur, list) else []
		for r in rows:
			cands = []
			for h in items:
				if not isinstance(h, dict):
					continue
				if h_filter and str(h.get("holder") or "").strip().lower() != h_filter:
					continue
				h_isin = str(h.get("isin") or "").strip().upper()
				h_tk = str(h.get("ticker") or "").strip().upper().replace(".NS", "").replace(".BO", "")
				h_nm = re.sub(r"\s+", " ", str(h.get("name") or "").strip().lower())
				rs = r["symbol"].strip().upper().replace(".NS", "").replace(".BO", "")
				rs_nm = re.sub(r"\s+", " ", r["symbol"].strip().lower())
				if r["isin"] and h_isin == r["isin"]:
					cands.append(h)
				elif rs and (rs == h_tk or (rs_nm and rs_nm == h_nm)):
					cands.append(h)
			if len(cands) == 1:
				hit = cands[0]
				new_cost = r["cost_basis"]
				if new_cost <= 0 and r["avg_price"] > 0 and flt(hit.get("units")) > 0:
					new_cost = round(r["avg_price"] * flt(hit.get("units")), 2)
				if new_cost > 0:
					hit["cost_basis"] = new_cost
					matched += 1
				else:
					unmatched.append(r["isin"] or r["symbol"])
			else:
				unmatched.append(r["isin"] or r["symbol"])
		return items

	_locked_update_default_json(f"family_holdings::{company}", _upd, default=[])
	frappe.db.commit()
	return {"ok": True, "matched": matched, "unmatched": unmatched[:20], "total_rows": len(rows)}
