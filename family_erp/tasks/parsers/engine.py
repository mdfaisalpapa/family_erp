# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Declarative JSON-driven PDF statement parser engine.

Supports:
- `line_regex`: single-line (and optional multi-line continuation) CC/bank statements
  (e.g. sbi_cc, kotak_cc, sc_cc, dbs_cc).
- `multiline_block`: fixed N-line repeating blocks (e.g. au_cc).
- Optional `running_balance` support can be layered in Stage 3 for hdfc_bank / canara_bank.
"""

from datetime import datetime
import json
import os
import re

_CONFIG_DIR = os.path.join(os.path.dirname(__file__), "configs")
_CONFIG_CACHE = {}

_FLAG_MAP = {
	"IGNORECASE": re.IGNORECASE,
	"I": re.IGNORECASE,
	"MULTILINE": re.MULTILINE,
	"M": re.MULTILINE,
	"DOTALL": re.DOTALL,
	"S": re.DOTALL,
}


def _compile_regex(pattern, flag_names=None):
	flags = 0
	for name in flag_names or []:
		flags |= _FLAG_MAP.get(str(name).upper(), 0)
	return re.compile(pattern, flags)


def list_parser_configs():
	"""Return sorted list of built-in JSON parser config keys."""
	if not os.path.isdir(_CONFIG_DIR):
		return []
	return sorted(
		fn[:-5] for fn in os.listdir(_CONFIG_DIR) if fn.endswith(".json") and not fn.startswith("_")
	)


def load_parser_config(parser_key):
	"""Load and return a built-in JSON parser config dict by key."""
	key = str(parser_key or "").strip().lower()
	if key in _CONFIG_CACHE:
		return _CONFIG_CACHE[key]
	path = os.path.join(_CONFIG_DIR, f"{key}.json")
	if not os.path.isfile(path):
		raise FileNotFoundError(f"Parser config '{key}' not found at {path}")
	with open(path, encoding="utf-8") as fh:
		cfg = json.load(fh)
	_CONFIG_CACHE[key] = cfg
	return cfg


def _get_helpers():
	from family_erp.tasks.parsers.indian_banks import _helpers

	return _helpers()


def _parse_date(raw_dt, config, rule, parse_date_val):
	raw = (raw_dt or "").strip()
	if not raw:
		return None
	if config.get("try_rule_date_format", True):
		date_fmt = getattr(rule, "date_format", "auto") or "auto"
		try:
			return parse_date_val(raw, date_fmt)
		except Exception:
			pass
	for fmt in config.get("date_formats") or []:
		try:
			return datetime.strptime(raw, fmt).date().isoformat()
		except Exception:
			continue
	return None


def _is_credit_match(match_dict, body_up, config, in_credits_section=False):
	credit_tokens = {str(t).upper() for t in (config.get("credit_tokens") or [])}
	for grp in ("dc", "cr"):
		val = (match_dict.get(grp) or "").strip().upper()
		if val and val in credit_tokens:
			return True
	sign_tokens = {str(t) for t in (config.get("credit_sign_tokens") or [])}
	sign_val = (match_dict.get("sign") or "").strip()
	if sign_val and sign_val in sign_tokens:
		return True
	if in_credits_section:
		return True
	body_hits = [str(s).upper() for s in (config.get("credit_body_contains") or [])]
	body_excl = [str(s).upper() for s in (config.get("credit_body_exclude") or [])]
	if body_hits and any(h in body_up for h in body_hits) and not any(b in body_up for b in body_excl):
		return True
	return False


def _build_item(tx_dt, tx_type, amt, narration, ref_no, override=None):
	item = {
		"tx_date": tx_dt,
		"value_date": tx_dt,
		"tx_type": tx_type,
		"amount": amt,
		"narration": narration,
		"reference_no": ref_no,
		"balance_after": None,
	}
	if override:
		item["target_account"] = override["target_account"]
		if override.get("default_counter_account"):
			item["suggested_account"] = override["default_counter_account"]
	return item


def _finalize(extracted, rule, meta, detected_suffixes, effective_section_filter, is_interest_or_charge_row):
	if effective_section_filter(rule) == "Interest & Charges Only":
		extracted = [item for item in extracted if is_interest_or_charge_row(item)]
	if isinstance(meta, dict):
		meta["detected_suffixes"] = detected_suffixes
	return extracted


def _run_line_regex(pages_text, rule, mappings, config, meta, helpers):
	_clean_hdfc_body, detect_page_suffix, effective_section_filter, is_interest_or_charge_row, parse_amount_val, parse_date_val, _ = helpers
	debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
	credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
	flags = config.get("regex_flags") or []

	raw_patterns = config.get("line_patterns")
	if not raw_patterns and config.get("line_regex"):
		raw_patterns = [{"regex": config["line_regex"]}]
	patterns = [
		(_compile_regex(p["regex"], p.get("flags", flags)), bool(p.get("prepend_ref_to_body")))
		for p in (raw_patterns or [])
	]

	ref_re = _compile_regex(config["ref_regex"]) if config.get("ref_regex") else None
	card_no_re = _compile_regex(config["card_no_regex"], config.get("card_no_flags") or flags) if config.get("card_no_regex") else None
	card_no_keywords = tuple(str(k).upper() for k in (config.get("card_no_keywords") or []))

	page_skip_prefixes = tuple(str(p).upper() for p in (config.get("page_skip_prefixes") or []))
	stop_prefixes = tuple(str(p).upper() for p in (config.get("stop_prefixes") or []))
	stop_resets_table = bool(config.get("stop_resets_table", False))
	stop_only_in_table = bool(config.get("stop_only_in_table", False))
	credit_sec_prefixes = tuple(str(p).upper() for p in (config.get("credit_section_prefixes") or []))
	debit_sec_prefixes = tuple(str(p).upper() for p in (config.get("debit_section_prefixes") or []))

	table_start_any = tuple(str(s).upper() for s in (config.get("table_start_any") or []))
	table_start_all = [
		tuple(str(part).upper() for part in grp) for grp in (config.get("table_start_all_of") or [])
	]
	needs_table = bool(table_start_any or table_start_all)

	cont_mode = (config.get("continuation_mode") or "none").lower()
	cont_skip_prefixes = tuple(str(p).upper() for p in (config.get("continuation_skip_prefixes") or []))
	cont_skip_contains = tuple(str(p).upper() for p in (config.get("continuation_skip_contains") or []))

	extracted = []
	detected_suffixes = []
	current_suffix = None
	in_table = not needs_table
	in_credits_section = False
	current_item = None

	def _flush():
		nonlocal current_item
		if current_item:
			current_item["narration"] = re.sub(r"\s+", " ", current_item["narration"]).strip()[:240]
			extracted.append(current_item)
			current_item = None

	def _match_line(text):
		for rx, prepend_ref in patterns:
			m = rx.match(text)
			if m:
				return m, prepend_ref
		return None, False

	def _is_table_start(up):
		if table_start_any and any(s in up for s in table_start_any):
			return True
		if table_start_all and any(all(part in up for part in grp) for grp in table_start_all):
			return True
		return False

	for page_txt in (pages_text or []):
		if not page_txt or not page_txt.strip():
			continue
		if page_skip_prefixes and any(page_txt.lstrip().upper().startswith(p) for p in page_skip_prefixes):
			continue

		if not card_no_re:
			detected = detect_page_suffix(page_txt, mappings.keys() if mappings else None)
			if detected:
				if detected not in detected_suffixes:
					detected_suffixes.append(detected)
				if mappings:
					if cont_mode == "append_until_next" and detected != current_suffix:
						_flush()
					current_suffix = detected

		lines = [ln.strip() for ln in page_txt.splitlines() if ln.strip()]
		idx = 0
		while idx < len(lines):
			ln = lines[idx]
			up = ln.upper()

			if credit_sec_prefixes and any(up.startswith(p) for p in credit_sec_prefixes):
				in_credits_section = True
				idx += 1
				continue
			if debit_sec_prefixes and any(up.startswith(p) for p in debit_sec_prefixes):
				in_credits_section = False
				idx += 1
				continue

			if needs_table and _is_table_start(up):
				if cont_mode == "append_until_next":
					_flush()
				in_table = True
				idx += 1
				continue

			if card_no_re:
				m_card = card_no_re.search(ln)
				if m_card and (not card_no_keywords or any(k in up for k in card_no_keywords)):
					suf = (m_card.group("suffix") if "suffix" in card_no_re.groupindex else m_card.group(2)).upper()
					if suf not in detected_suffixes:
						detected_suffixes.append(suf)
					if mappings:
						current_suffix = suf
					idx += 1
					continue

			if stop_prefixes and (not stop_only_in_table or in_table) and any(up.startswith(p) for p in stop_prefixes):
				if cont_mode == "append_until_next":
					_flush()
				if stop_resets_table:
					in_table = False
				break

			if not in_table:
				idx += 1
				continue

			override = mappings.get(current_suffix) if (mappings and current_suffix) else None
			if override and override.get("skip"):
				idx += 1
				continue

			m, prepend_ref = _match_line(ln)
			if m:
				if cont_mode == "append_until_next":
					_flush()
				gd = m.groupdict()
				tx_dt = _parse_date(gd.get("date"), config, rule, parse_date_val)
				if not tx_dt:
					idx += 1
					continue
				amt = parse_amount_val(gd.get("amt"))
				if amt is None or amt <= 0:
					idx += 1
					continue
				body = re.sub(r"\s+", " ", (gd.get("body") or "")).strip()
				ref_no = (gd.get("ref") or "").strip()
				if prepend_ref and ref_no:
					body = f"{ref_no} - {body}"
				if not ref_no and ref_re:
					rm = ref_re.search(body)
					if rm:
						ref_no = rm.group(1)

				if cont_mode == "next_line" and idx + 1 < len(lines):
					nxt = lines[idx + 1]
					nxt_up = nxt.upper()
					nxt_m, _ = _match_line(nxt)
					if (
						not nxt_m
						and not (card_no_re and card_no_re.search(nxt))
						and not (stop_prefixes and any(nxt_up.startswith(p) for p in stop_prefixes))
						and not (cont_skip_contains and any(mk in nxt_up for mk in cont_skip_contains))
						and not (cont_skip_prefixes and any(nxt_up.startswith(p) for p in cont_skip_prefixes))
					):
						body = f"{body} {nxt}".strip()
						idx += 1

				is_credit = _is_credit_match(gd, body.upper(), config, in_credits_section=in_credits_section)
				tx_type = credit_type if is_credit else debit_type
				item = _build_item(tx_dt, tx_type, amt, body if cont_mode == "append_until_next" else body[:240], ref_no, override)
				if cont_mode == "append_until_next":
					current_item = item
				else:
					extracted.append(item)
			elif cont_mode == "append_until_next" and current_item is not None:
				if not (cont_skip_prefixes and any(up.startswith(p) for p in cont_skip_prefixes)):
					current_item["narration"] += " " + ln

			idx += 1

	if cont_mode == "append_until_next":
		_flush()

	return _finalize(extracted, rule, meta, detected_suffixes, effective_section_filter, is_interest_or_charge_row)


def _run_multiline_block(pages_text, rule, mappings, config, meta, helpers):
	_clean_hdfc_body, detect_page_suffix, effective_section_filter, is_interest_or_charge_row, parse_amount_val, parse_date_val, _ = helpers
	debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
	credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
	flags = config.get("regex_flags") or []

	section_start = config.get("section_start") or ""
	block_specs = config.get("block_regexes") or []
	block_size = len(block_specs)
	compiled = [
		(_compile_regex(spec["regex"], spec.get("flags", flags)) if isinstance(spec, dict) else (_compile_regex(spec, flags) if spec else None))
		for spec in block_specs
	]
	date_template = config.get("date_template") or "{date}"
	stop_prefixes = tuple(str(p).lower() for p in (config.get("stop_prefixes") or []))
	stop_re = _compile_regex(config["stop_regex"], flags) if config.get("stop_regex") else None

	extracted = []
	detected_suffixes = []
	current_suffix = None

	for page_txt in (pages_text or []):
		if not page_txt:
			continue
		detected = detect_page_suffix(page_txt, mappings.keys() if mappings else None)
		if detected:
			if detected not in detected_suffixes:
				detected_suffixes.append(detected)
			if mappings:
				current_suffix = detected
		if section_start and section_start not in page_txt:
			continue
		override = mappings.get(current_suffix) if (mappings and current_suffix) else None
		if override and override.get("skip"):
			continue

		tx_section = page_txt[page_txt.find(section_start) + len(section_start) :] if section_start else page_txt
		lines = [ln.strip() for ln in tx_section.splitlines() if ln.strip()]
		idx = 0
		while idx + block_size - 1 < len(lines):
			ln0 = lines[idx]
			low = ln0.lower()
			if (stop_prefixes and any(low.startswith(p) for p in stop_prefixes)) or (stop_re and stop_re.match(low)):
				break
			merged = {}
			matched = True
			for offset, rx in enumerate(compiled):
				if rx is None:
					continue
				m = rx.match(lines[idx + offset])
				if not m:
					matched = False
					break
				merged.update(m.groupdict())
			if matched:
				raw_dt = date_template.format(**{k: (v or "").strip() for k, v in merged.items()})
				tx_dt = _parse_date(raw_dt, config, rule, parse_date_val)
				if not tx_dt:
					idx += block_size
					continue
				amt = parse_amount_val(merged.get("amt"))
				if amt is not None and amt > 0:
					is_credit = _is_credit_match(merged, ln0.upper(), config)
					tx_type = credit_type if is_credit else debit_type
					narration = re.sub(r"\s+", " ", ln0).strip()[:240]
					extracted.append(_build_item(tx_dt, tx_type, amt, narration, "", override))
				idx += block_size
				continue
			idx += 1

	return _finalize(extracted, rule, meta, detected_suffixes, effective_section_filter, is_interest_or_charge_row)


def extract_rows_with_config(pages_text, rule, mappings, config, meta=None, helpers=None):
	"""Run the declarative JSON parser engine for `config` against `pages_text`."""
	h = helpers if helpers is not None else _get_helpers()
	mode = (config.get("mode") or "line_regex").lower()
	if mode == "multiline_block":
		return _run_multiline_block(pages_text, rule, mappings, config, meta, h)
	if mode == "line_regex":
		return _run_line_regex(pages_text, rule, mappings, config, meta, h)
	raise ValueError(f"Unsupported parser mode: {mode}")


def extract_rows_by_key(parser_key, pages_text, rule, mappings, meta=None, helpers=None):
	"""Load built-in JSON config `parser_key` and execute it."""
	cfg = load_parser_config(parser_key)
	return extract_rows_with_config(pages_text, rule, mappings, cfg, meta=meta, helpers=helpers)
