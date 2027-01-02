# Copyright (c) 2026, Mohammed Faisal and contributors
# For license information, please see license.txt

"""Declarative JSON-driven PDF statement parser engine.

Supports:
- `line_regex`: single-line (and optional multi-line continuation) CC statements
  (sbi_cc, kotak_cc, sc_cc, dbs_cc, axis_cc).
- `multiline_block`: fixed N-line repeating blocks (au_cc).
- `running_balance`: bank statements with running balance & delta Dr/Cr inference
  (hdfc_bank, canara_bank).
- `prev_fragment_line`: HDFC CC layout with wrapped previous-line descriptions & optional
  `post_hook` (hdfc_cc_pdf + Infinia Reward Points).
- `extract_cc_meta_from_config`: declarative CC statement metadata extractor (`_cc_meta.json`).
"""

from datetime import datetime
import json
import os
import re
import string

_CONFIG_DIR = os.path.join(os.path.dirname(__file__), "configs")
_CONFIG_CACHE = {}

ALLOWED_PARSER_MODES = ("line_regex", "multiline_block", "running_balance", "prev_fragment_line")
MAX_CONFIG_JSON_BYTES = 32 * 1024
MAX_REGEX_LENGTH = 400
MAX_PATTERNS_COUNT = 25
_KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_LIST_OF_STR_KEYS = (
	"stop_prefixes",
	"stop_contains",
	"page_skip_prefixes",
	"page_break_prefixes",
	"header_skip_prefixes",
	"header_skip_contains",
	"continuation_skip_prefixes",
	"continuation_skip_contains",
	"credit_section_prefixes",
	"debit_section_prefixes",
	"card_no_keywords",
	"trailing_skip_contains",
	"prev_skip_contains",
)
# Heuristic ReDoS detectors:
# 1. Nested quantifiers inside a group repeated by +, *, {m,}, or large {m,n} (n >= 10), outside character classes
_REDOS_NESTED_QUANT_RE = re.compile(
	r"\((?:[^()\\\[\]]|\\.|\[[^\]]*\])*(?:[+*]|\{\d+,\s*\}|\{\d*,\s*\d{2,}\})(?:[^()\\\[\]]|\\.|\[[^\]]*\])*\)\s*(?:[+*]|\{\d+,\s*\}|\{\d*,\s*[1-9]\d+\})"
)
# 2. Repeated group with alternation (e.g. (a|a)+, (?:a|b|a)+, (.*|x)+)
_REDOS_ALT_REPEAT_RE = re.compile(
	r"\((?:\?:|\?P<[A-Za-z_][A-Za-z0-9_]*>)?([^()]+)\)\s*(?:[+*]|\{\d+(?:,\d*)?\})"
)
_REGEX_FIELD_KEYS = (
	"line_regex",
	"ref_regex",
	"card_no_regex",
	"stop_regex",
	"value_date_regex",
	"opening_balance_regex",
	"summary_opening_balance_regex",
	"trailing_fragment_regex",
	"trailing_exclude_regex",
	"prev_title_name_regex",
	"prev_strip_suffix_regex",
)

_FLAG_MAP = {
	"IGNORECASE": re.IGNORECASE,
	"I": re.IGNORECASE,
	"MULTILINE": re.MULTILINE,
	"M": re.MULTILINE,
	"DOTALL": re.DOTALL,
	"S": re.DOTALL,
}

_POST_HOOKS = {}


def register_post_hook(name, fn):
	_POST_HOOKS[str(name).strip().lower()] = fn


def clear_parser_config_cache(parser_key=None):
	if parser_key:
		key = str(parser_key).strip().lower()
		_CONFIG_CACHE.pop(key, None)
	else:
		_CONFIG_CACHE.clear()


def _has_nested_quantifier_in_parens(pattern):
	"""Detect nested quantifiers across arbitrary paren depth, e.g. `((a+)b)+`."""
	stack = []
	in_class = False
	i = 0
	n = len(pattern)
	while i < n:
		ch = pattern[i]
		if ch == "\\" and i + 1 < n:
			i += 2
			continue
		if in_class:
			if ch == "]":
				in_class = False
			i += 1
			continue
		if ch == "[":
			in_class = True
			i += 1
			continue
		if ch == "(":
			stack.append(False)
			i += 1
			continue
		if ch == ")" and stack:
			has_q = stack.pop()
			j = i + 1
			while j < n and pattern[j].isspace():
				j += 1
			is_rep = False
			if j < n:
				if pattern[j] in ("+", "*"):
					is_rep = True
				elif pattern[j] == "{":
					mq = re.match(r"\{(\d+)(?:,(\d*))?\}", pattern[j:])
					if mq:
						hi = mq.group(2)
						if hi == "" or (hi is not None and int(hi) >= 10):
							is_rep = True
			if is_rep and has_q:
				return True
			if stack and (has_q or is_rep):
				stack[-1] = True
			i += 1
			continue
		if stack:
			if ch in ("+", "*"):
				stack[-1] = True
			elif ch == "{":
				mq = re.match(r"\{(\d+)(?:,(\d*))?\}", pattern[i:])
				if mq:
					hi = mq.group(2)
					if hi == "" or (hi is not None and int(hi) >= 10):
						stack[-1] = True
					i += mq.end()
					continue
		i += 1
	return False


def _has_unsafe_quantifier(pattern):
	if _REDOS_NESTED_QUANT_RE.search(pattern) or _has_nested_quantifier_in_parens(pattern):
		return True
	for m in _REDOS_ALT_REPEAT_RE.finditer(pattern):
		inner = m.group(1)
		if "|" not in inner:
			continue
		branches = [b.strip() for b in inner.split("|")]
		if any(tok in (".*", ".+") for tok in branches):
			return True
		for i, a in enumerate(branches):
			for b in branches[i + 1 :]:
				if a == b or (a and b and (a.startswith(b) or b.startswith(a))):
					return True
	return False


def _check_safe_regex(pattern, field_label, errors, flag_names=None):
	if not isinstance(pattern, str) or not pattern.strip():
		errors.append(f"{field_label} must be a non-empty regex string")
		return None
	if len(pattern) > MAX_REGEX_LENGTH:
		errors.append(f"{field_label} exceeds max length ({MAX_REGEX_LENGTH})")
		return None
	if flag_names is not None:
		if not isinstance(flag_names, list):
			errors.append(f"{field_label} flags must be a list")
			return None
		bad_flags = [f for f in flag_names if str(f).upper() not in _FLAG_MAP]
		if bad_flags:
			errors.append(f"{field_label} has unsupported regex flag(s): {', '.join(map(str, bad_flags))}")
			return None
	if _has_unsafe_quantifier(pattern):
		errors.append(f"{field_label} contains unsafe nested quantifiers or overlapping repeated alternation (potential ReDoS)")
		return None
	try:
		return _compile_regex(pattern, flag_names)
	except re.error as exc:
		errors.append(f"{field_label} failed to compile: {exc}")
		return None


def _validate_date_template(date_template, known_groups, errors):
	if not isinstance(date_template, str) or not date_template.strip():
		errors.append("date_template must be a non-empty string")
		return
	if len(date_template) > 80:
		errors.append("date_template exceeds max length (80)")
		return
	fmt = string.Formatter()
	try:
		parsed = list(fmt.parse(date_template))
	except ValueError as exc:
		errors.append(f"date_template is malformed: {exc}")
		return
	for _lit, field_name, format_spec, conversion in parsed:
		if field_name is None:
			continue
		if format_spec or conversion:
			errors.append("date_template placeholders must not include format specs or conversions")
			return
		if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", field_name):
			errors.append(f"date_template contains invalid placeholder '{field_name}'")
			return
		if known_groups is not None and field_name not in known_groups:
			errors.append(f"date_template placeholder '{{{field_name}}}' is not captured by block_regexes")
			return


def validate_parser_config(config, allow_post_hook=True):
	"""Validate a JSON parser config dict for schema correctness and safe regex compilation.

	Returns `(ok: bool, errors: list[str])`.
	"""
	errors = []
	if isinstance(config, str):
		if len(config.encode("utf-8")) > MAX_CONFIG_JSON_BYTES:
			return False, [f"Config JSON exceeds {MAX_CONFIG_JSON_BYTES} bytes"]
		try:
			config = json.loads(config)
		except Exception as exc:
			return False, [f"Invalid JSON: {exc}"]
	if not isinstance(config, dict):
		return False, ["Config must be a JSON object"]
	if len(json.dumps(config).encode("utf-8")) > MAX_CONFIG_JSON_BYTES:
		return False, [f"Config JSON exceeds {MAX_CONFIG_JSON_BYTES} bytes"]

	raw_mode = config.get("mode")
	if raw_mode is not None and not isinstance(raw_mode, str):
		errors.append("mode must be a string")
		mode = "line_regex"
	else:
		mode = (raw_mode or "line_regex").lower()
	if mode not in ALLOWED_PARSER_MODES:
		errors.append(f"Unsupported mode '{mode}'. Allowed: {', '.join(ALLOWED_PARSER_MODES)}")

	post_hook = config.get("post_hook")
	if post_hook is not None and not isinstance(post_hook, str):
		errors.append("post_hook must be a string")
	elif not allow_post_hook and post_hook:
		errors.append("Custom parser templates may not specify 'post_hook'")

	for list_key in _LIST_OF_STR_KEYS:
		lv = config.get(list_key)
		if lv is not None and (not isinstance(lv, list) or not all(isinstance(x, str) for x in lv)):
			errors.append(f"{list_key} must be a list of strings")

	base_flags = config.get("regex_flags")
	if base_flags is not None:
		if not isinstance(base_flags, list):
			errors.append("regex_flags must be a list")
			base_flags = []
		else:
			bad = [f for f in base_flags if str(f).upper() not in _FLAG_MAP]
			if bad:
				errors.append(f"Unsupported regex_flags: {', '.join(map(str, bad))}")
	else:
		base_flags = []

	compiled_fields = {}
	for key in _REGEX_FIELD_KEYS:
		if config.get(key):
			extra_flags = config.get("ref_flags") if key == "ref_regex" else (config.get("card_no_flags") if key == "card_no_regex" else None)
			compiled_fields[key] = _check_safe_regex(config[key], key, errors, extra_flags if extra_flags is not None else base_flags)

	# Validate card_no_group bounds
	card_rx = compiled_fields.get("card_no_regex")
	if card_rx is not None and config.get("card_no_group") is not None:
		grp = config.get("card_no_group")
		if not isinstance(grp, int) or isinstance(grp, bool) or grp < 0 or grp > card_rx.groups:
			errors.append(f"card_no_group must be an integer between 0 and {card_rx.groups}")

	line_patterns = config.get("line_patterns")
	if line_patterns is not None and not isinstance(line_patterns, list):
		errors.append("line_patterns must be a list")
		line_patterns = []
	elif line_patterns and len(line_patterns) > MAX_PATTERNS_COUNT:
		errors.append(f"line_patterns exceeds max count ({MAX_PATTERNS_COUNT})")
		line_patterns = line_patterns[:MAX_PATTERNS_COUNT]
	for i, pat in enumerate(line_patterns or []):
		if not isinstance(pat, dict):
			errors.append(f"line_patterns[{i}] must be an object")
			continue
		_check_safe_regex(pat.get("regex"), f"line_patterns[{i}].regex", errors, pat.get("flags") if pat.get("flags") is not None else base_flags)

	ref_regexes = config.get("ref_regexes")
	if ref_regexes is not None and not isinstance(ref_regexes, list):
		errors.append("ref_regexes must be a list")
		ref_regexes = []
	elif ref_regexes and len(ref_regexes) > MAX_PATTERNS_COUNT:
		errors.append(f"ref_regexes exceeds max count ({MAX_PATTERNS_COUNT})")
		ref_regexes = ref_regexes[:MAX_PATTERNS_COUNT]
	for i, spec in enumerate(ref_regexes or []):
		if isinstance(spec, dict):
			_check_safe_regex(spec.get("regex"), f"ref_regexes[{i}].regex", errors, spec.get("flags"))
		elif spec is not None:
			_check_safe_regex(spec, f"ref_regexes[{i}]", errors)

	block_regexes = config.get("block_regexes")
	block_groups = set()
	if block_regexes is not None and not isinstance(block_regexes, list):
		errors.append("block_regexes must be a list")
		block_regexes = []
	elif block_regexes and len(block_regexes) > MAX_PATTERNS_COUNT:
		errors.append(f"block_regexes exceeds max count ({MAX_PATTERNS_COUNT})")
		block_regexes = block_regexes[:MAX_PATTERNS_COUNT]
	for i, spec in enumerate(block_regexes or []):
		if spec is None:
			continue
		rx = None
		if isinstance(spec, dict):
			rx = _check_safe_regex(spec.get("regex"), f"block_regexes[{i}].regex", errors, spec.get("flags") if spec.get("flags") is not None else base_flags)
		elif isinstance(spec, str):
			rx = _check_safe_regex(spec, f"block_regexes[{i}]", errors, base_flags)
		else:
			errors.append(f"block_regexes[{i}] must be a regex string or object")
		if rx is not None:
			block_groups.update(rx.groupindex.keys())

	if config.get("date_template") is not None:
		_validate_date_template(config.get("date_template"), block_groups if mode == "multiline_block" else None, errors)

	if mode == "line_regex" and not config.get("line_regex") and not line_patterns:
		errors.append("line_regex mode requires 'line_regex' or 'line_patterns'")
	if mode == "running_balance" and not line_patterns:
		errors.append("running_balance mode requires 'line_patterns'")
	if mode == "multiline_block" and not block_regexes:
		errors.append("multiline_block mode requires 'block_regexes'")
	if mode == "prev_fragment_line" and not config.get("line_regex"):
		errors.append("prev_fragment_line mode requires 'line_regex'")

	return len(errors) == 0, errors


def _compile_regex(pattern, flag_names=None):
	flags = 0
	for name in flag_names or []:
		flags |= _FLAG_MAP.get(str(name).upper(), 0)
	return re.compile(pattern, flags)


def list_parser_configs():
	"""Return sorted list of built-in JSON parser config keys (excluding `_` meta files)."""
	if not os.path.isdir(_CONFIG_DIR):
		return []
	return sorted(
		fn[:-5] for fn in os.listdir(_CONFIG_DIR) if fn.endswith(".json") and not fn.startswith("_")
	)


def _load_db_template_config(parser_key, family_group=None):
	"""Return active `Statement Parser Template` JSON config (group-private > global), or None."""
	if not parser_key or str(parser_key).startswith("_"):
		return None
	try:
		import frappe

		if not frappe.db or not frappe.db.table_exists("Statement Parser Template"):
			return None
		if family_group:
			raw = frappe.db.get_value(
				"Statement Parser Template",
				{"template_key": parser_key, "family_group": family_group, "is_active": 1},
				"config_json",
			)
			if raw:
				try:
					return json.loads(raw)
				except Exception as exc:
					frappe.logger("family_erp").warning(
						f"Corrupt Statement Parser Template '{parser_key}' for group '{family_group}': {exc}"
					)
		raw_global = frappe.db.get_value(
			"Statement Parser Template",
			{"template_key": parser_key, "is_active": 1, "family_group": ["in", ["", None]]},
			"config_json",
		)
		if raw_global:
			try:
				return json.loads(raw_global)
			except Exception as exc:
				frappe.logger("family_erp").warning(
					f"Corrupt global Statement Parser Template '{parser_key}': {exc}"
				)
	except Exception:
		return None
	return None


def _safe_config_path(parser_key):
	key = str(parser_key or "").strip().lower()
	if not _KEY_RE.match(key):
		return None
	base_dir = os.path.realpath(_CONFIG_DIR)
	cand = os.path.realpath(os.path.join(base_dir, f"{key}.json"))
	if not cand.startswith(base_dir + os.sep):
		return None
	return cand


def load_parser_config(parser_key, family_group=None):
	"""Load JSON parser config: DB tenant template > DB global template > built-in JSON file."""
	key = str(parser_key or "").strip().lower()
	if not _KEY_RE.match(key):
		raise FileNotFoundError(f"Invalid parser config key '{parser_key}'")
	if not key.startswith("_"):
		db_cfg = _load_db_template_config(key, family_group=family_group)
		if isinstance(db_cfg, dict):
			return db_cfg
	if key in _CONFIG_CACHE:
		return _CONFIG_CACHE[key]
	path = _safe_config_path(key)
	if not path or not os.path.isfile(path):
		raise FileNotFoundError(f"Parser config '{key}' not found")
	with open(path, encoding="utf-8") as fh:
		cfg = json.load(fh)
	_CONFIG_CACHE[key] = cfg
	return cfg


def has_parser_config(parser_key, family_group=None):
	key = str(parser_key or "").strip().lower()
	if not key or key.startswith("_") or not _KEY_RE.match(key):
		return False
	if _load_db_template_config(key, family_group=family_group) is not None:
		return True
	path = _safe_config_path(key)
	return bool(path and os.path.isfile(path))


def _get_helpers():
	from family_erp.tasks.parsers.indian_banks import _helpers

	return _helpers()


def _parse_date(raw_dt, config, rule, parse_date_val, default_rule_fmt=None):
	raw = (raw_dt or "").strip()
	if not raw:
		return None
	date_fmt = getattr(rule, "date_format", "auto") or "auto"
	explicit_rule_fmt = date_fmt if date_fmt != "auto" else None
	cfg_fmts = config.get("date_formats") or []
	if config.get("try_rule_date_format", True) and explicit_rule_fmt:
		try:
			return parse_date_val(raw, explicit_rule_fmt)
		except Exception:
			pass
	if cfg_fmts:
		for fmt in cfg_fmts:
			try:
				return datetime.strptime(raw, fmt).date().isoformat()
			except Exception:
				continue
	if config.get("try_rule_date_format", True):
		eff_fmt = explicit_rule_fmt or default_rule_fmt or "auto"
		try:
			return parse_date_val(raw, eff_fmt)
		except Exception:
			pass
	return None


def _is_credit_match(match_dict, body_up, config, in_credits_section=False, body_raw=""):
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
	if config.get("credit_body_plus_prefix") and re.match(r"^\+\s+", body_raw or ""):
		return True
	body_prefixes = tuple(str(s).upper() for s in (config.get("credit_body_prefixes") or []))
	if body_prefixes and any(body_up.startswith(p) for p in body_prefixes):
		return True
	body_hits = [str(s).upper() for s in (config.get("credit_body_contains") or [])]
	body_excl = [str(s).upper() for s in (config.get("credit_body_exclude") or [])]
	if body_hits and any(h in body_up for h in body_hits) and not any(b in body_up for b in body_excl):
		return True
	return False


def _extract_ref(body, ref_regexes):
	for rx in ref_regexes:
		rm = rx.search(body)
		if rm:
			return (rm.group(1) if rx.groups >= 1 else rm.group(0)).strip()
	return ""


def _compile_ref_regexes(config):
	out = []
	for spec in config.get("ref_regexes") or []:
		if isinstance(spec, dict):
			out.append(_compile_regex(spec["regex"], spec.get("flags")))
		else:
			out.append(_compile_regex(spec))
	if not out and config.get("ref_regex"):
		out.append(_compile_regex(config["ref_regex"], config.get("ref_flags")))
	return out


def _build_item(tx_dt, tx_type, amt, narration, ref_no, override=None, value_date=None, balance_after=None):
	item = {
		"tx_date": tx_dt,
		"value_date": value_date if value_date is not None else tx_dt,
		"tx_type": tx_type,
		"amount": amt,
		"narration": narration,
		"reference_no": ref_no,
		"balance_after": balance_after,
	}
	if override:
		item["target_account"] = override["target_account"]
		if override.get("default_counter_account"):
			item["suggested_account"] = override["default_counter_account"]
	return item


def _finalize(extracted, pages_text, rule, meta, detected_suffixes, config, effective_section_filter, is_interest_or_charge_row, allow_post_hook=True):
	is_interest_only = bool(config.get("apply_section_filter", True)) and effective_section_filter(rule) == "Interest & Charges Only"
	if is_interest_only:
		extracted = [item for item in extracted if is_interest_or_charge_row(item)]
	elif allow_post_hook:
		hook_name = (config.get("post_hook") or "").strip().lower()
		if hook_name and hook_name in _POST_HOOKS:
			extra = _POST_HOOKS[hook_name](pages_text, rule)
			if isinstance(extra, list):
				extracted.extend(extra)
			elif extra:
				extracted.append(extra)
	if isinstance(meta, dict):
		meta["detected_suffixes"] = detected_suffixes
	return extracted


def _run_line_regex(pages_text, rule, mappings, config, meta, helpers, allow_post_hook=True):
	_clean_hdfc_body, detect_page_suffix, effective_section_filter, is_interest_or_charge_row, parse_amount_val, parse_date_val, _ = helpers
	debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
	credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
	flags = config.get("regex_flags") or []
	default_rule_fmt = config.get("default_rule_date_format")

	raw_patterns = config.get("line_patterns")
	if not raw_patterns and config.get("line_regex"):
		raw_patterns = [{"regex": config["line_regex"]}]
	patterns = [
		(_compile_regex(p["regex"], p.get("flags", flags)), bool(p.get("prepend_ref_to_body")))
		for p in (raw_patterns or [])
	]

	ref_regexes = _compile_ref_regexes(config)
	card_no_flags = config.get("card_no_flags")
	card_no_re = _compile_regex(config["card_no_regex"], card_no_flags if card_no_flags is not None else flags) if config.get("card_no_regex") else None
	card_no_keywords = tuple(str(k).upper() for k in (config.get("card_no_keywords") or []))
	if config.get("card_no_group") is not None:
		card_no_group = config["card_no_group"]
	elif card_no_re is not None:
		card_no_group = 2 if card_no_re.groups >= 2 else (1 if card_no_re.groups == 1 else 0)
	else:
		card_no_group = 2
	card_no_in_table = bool(config.get("card_no_in_table_loop", False))
	card_no_flush = bool(config.get("card_no_flush", False))
	page_suffix_only_if_unset = bool(config.get("page_suffix_only_if_unset", False))

	page_skip_prefixes = tuple(str(p).upper() for p in (config.get("page_skip_prefixes") or []))
	page_break_prefixes = tuple(str(p).upper() for p in (config.get("page_break_prefixes") or []))
	stop_prefixes = tuple(str(p).upper() for p in (config.get("stop_prefixes") or []))
	stop_resets_table = bool(config.get("stop_resets_table", False))
	stop_only_in_table = bool(config.get("stop_only_in_table", False))
	stop_breaks_page = bool(config.get("stop_breaks_page", True))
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
	ref_on_flush = bool(config.get("ref_on_flush", False))

	extracted = []
	detected_suffixes = []
	current_suffix = None
	last_item_suffix = None
	in_table = not needs_table
	in_credits_section = False
	current_item = None

	def _flush():
		nonlocal current_item
		if current_item:
			body = re.sub(r"\s+", " ", current_item["narration"]).strip()
			if ref_on_flush and not current_item.get("reference_no") and ref_regexes:
				current_item["reference_no"] = _extract_ref(body, ref_regexes)
			current_item["narration"] = body[:240]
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

		if not card_no_re or card_no_in_table:
			detected = detect_page_suffix(page_txt, mappings.keys() if mappings else None)
			if detected:
				if detected not in detected_suffixes:
					detected_suffixes.append(detected)
				if mappings and (not page_suffix_only_if_unset or current_suffix is None):
					if cont_mode == "append_until_next" and detected != current_suffix and not card_no_in_table:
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
				if cont_mode == "append_until_next" and not card_no_in_table:
					_flush()
				in_table = True
				idx += 1
				continue

			if page_break_prefixes and any(up.startswith(p) for p in page_break_prefixes):
				if cont_mode == "append_until_next":
					_flush()
				break

			if card_no_re:
				m_card = card_no_re.search(ln)
				if m_card and (not card_no_keywords or any(k in up for k in card_no_keywords)):
					if card_no_flush:
						_flush()
					suf = (m_card.group("suffix") if "suffix" in card_no_re.groupindex else m_card.group(card_no_group)).upper()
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
				if stop_breaks_page:
					break
				idx += 1
				continue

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
				tx_dt = _parse_date(gd.get("date"), config, rule, parse_date_val, default_rule_fmt=default_rule_fmt)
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
				if not ref_no and not ref_on_flush and ref_regexes:
					ref_no = _extract_ref(body, ref_regexes)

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

				is_credit = _is_credit_match(gd, body.upper(), config, in_credits_section=in_credits_section, body_raw=body)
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

	return _finalize(extracted, pages_text, rule, meta, detected_suffixes, config, effective_section_filter, is_interest_or_charge_row, allow_post_hook=allow_post_hook)


def _run_multiline_block(pages_text, rule, mappings, config, meta, helpers, allow_post_hook=True):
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
	last_item_suffix = None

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

	return _finalize(extracted, pages_text, rule, meta, detected_suffixes, config, effective_section_filter, is_interest_or_charge_row, allow_post_hook=allow_post_hook)


def _run_running_balance(pages_text, rule, mappings, config, meta, helpers, allow_post_hook=True):
	_clean_hdfc_body, detect_page_suffix, effective_section_filter, is_interest_or_charge_row, parse_amount_val, parse_date_val, _ = helpers
	debit_type = getattr(rule, "debit_tx_type", "Expense") or "Expense"
	credit_type = getattr(rule, "credit_tx_type", "Income") or "Income"
	flags = config.get("regex_flags") or []
	default_rule_fmt = config.get("default_rule_date_format")

	patterns = [
		(_compile_regex(p["regex"], p.get("flags", flags)), p.get("kind", "single"))
		for p in (config.get("line_patterns") or [])
	]
	ref_regexes = _compile_ref_regexes(config)
	value_date_re = _compile_regex(config["value_date_regex"], ["IGNORECASE"]) if config.get("value_date_regex") else None
	opening_bal_re = _compile_regex(config["opening_balance_regex"], ["IGNORECASE"]) if config.get("opening_balance_regex") else None
	opening_bal_prefix = (config.get("opening_balance_prefix") or "").upper()

	table_start_all = [tuple(str(x).upper() for x in grp) for grp in (config.get("table_start_all_of") or [])]
	page_reset_prefixes = tuple(str(p).upper() for p in (config.get("page_reset_prefixes") or []))
	stop_prefixes = tuple(str(p).upper() for p in (config.get("stop_prefixes") or []))
	stop_contains = tuple(str(p).upper() for p in (config.get("stop_contains") or []))
	stop_resets_table = bool(config.get("stop_resets_table", False))
	header_skip_prefixes = tuple(str(p).upper() for p in (config.get("header_skip_prefixes") or []))
	header_skip_contains = tuple(str(p).upper() for p in (config.get("header_skip_contains") or []))
	pending_before = bool(config.get("pending_narration_before", False))
	signed_bal_dc = bool(config.get("signed_balance_dc", False))
	reverse_if_desc = bool(config.get("reverse_if_descending", False))
	flush_value_date = bool(config.get("extract_value_date_on_flush", False))

	def _parse_signed_bal(num_str, dc_str=None):
		val = parse_amount_val(num_str)
		if val is None or not signed_bal_dc:
			return val
		dc = (dc_str or "").strip().lower()
		if dc == "dr":
			return -abs(val)
		if dc == "cr":
			return abs(val)
		return val

	detected_suffixes = []
	current_suffix = None
	in_table = False
	pending_narr = []
	current_item = None
	prev_bal = None
	summary_ob_regex = config.get("summary_opening_balance_regex")
	if summary_ob_regex:
		m_sob = _compile_regex(summary_ob_regex, ["IGNORECASE"]).search("\n".join(pages_text or []))
		if m_sob:
			prev_bal = _parse_signed_bal(m_sob.group(1), m_sob.group(2) if m_sob.lastindex and m_sob.lastindex >= 2 else None)
	segments = []
	current_seg = {"opening_bal": prev_bal, "rows": []}

	def _flush_item():
		nonlocal current_item
		if not current_item:
			return
		body = re.sub(r"\s+", " ", current_item["narration"]).strip()
		if not current_item.get("reference_no") and ref_regexes:
			current_item["reference_no"] = _extract_ref(body, ref_regexes)
		if flush_value_date and not current_item.get("value_date") and value_date_re:
			vdt_m = value_date_re.search(body)
			if vdt_m:
				try:
					current_item["value_date"] = parse_date_val(vdt_m.group(1), "DD/MM/YYYY")
				except Exception:
					pass
		if not current_item.get("value_date"):
			current_item["value_date"] = current_item["tx_date"]
		current_item["narration"] = body[:240]
		current_seg["rows"].append(current_item)
		current_item = None

	def _flush_seg():
		nonlocal current_seg, prev_bal
		_flush_item()
		if current_seg["rows"]:
			segments.append(current_seg)
			current_seg = {"opening_bal": None, "rows": []}
			prev_bal = None

	for page_txt in (pages_text or []):
		if not page_txt or not page_txt.strip():
			continue
		detected = detect_page_suffix(page_txt, mappings.keys() if mappings else None)
		if detected:
			if detected not in detected_suffixes:
				detected_suffixes.append(detected)
			if mappings and detected in mappings:
				if current_suffix is not None and detected != current_suffix:
					_flush_seg()
					pending_narr = []
					in_table = False
				current_suffix = detected
		override = mappings.get(current_suffix) if (mappings and current_suffix) else None
		if override and override.get("skip"):
			continue

		for raw_ln in page_txt.splitlines():
			ln = raw_ln.strip()
			if not ln:
				continue
			up = ln.upper()

			if opening_bal_prefix and up.startswith(opening_bal_prefix):
				pending_narr = []
				if opening_bal_re and current_seg["opening_bal"] is None:
					m_ob = opening_bal_re.search(ln)
					if m_ob:
						current_seg["opening_bal"] = _parse_signed_bal(m_ob.group(1), m_ob.group(2) if opening_bal_re.groups >= 2 else None)
				in_table = True
				continue
			if table_start_all and any(all(part in up for part in grp) for grp in table_start_all):
				in_table = True
				continue
			if not in_table:
				continue
			if page_reset_prefixes and up.startswith(page_reset_prefixes):
				_flush_item()
				pending_narr = []
				in_table = False
				continue
			if (stop_prefixes and any(up.startswith(p) for p in stop_prefixes)) or (stop_contains and any(c in up for c in stop_contains)):
				_flush_item()
				pending_narr = []
				if stop_resets_table:
					in_table = False
				break
			if not pending_before and (
				(header_skip_prefixes and any(up.startswith(h) for h in header_skip_prefixes))
				or (header_skip_contains and any(h in up for h in header_skip_contains))
			):
				continue

			hit_m = None
			hit_kind = None
			for rx, kind in patterns:
				m = rx.match(ln)
				if m:
					hit_m = m
					hit_kind = kind
					break

			if hit_m:
				_flush_item()
				gd = hit_m.groupdict()
				tx_dt = _parse_date(gd.get("date"), config, rule, parse_date_val, default_rule_fmt=default_rule_fmt)
				if not tx_dt:
					pending_narr = []
					continue
				bal = _parse_signed_bal(gd.get("bal"), gd.get("bal_dc"))

				if hit_kind == "wd_dep":
					wd_s = (gd.get("wd") or "").strip()
					dep_s = (gd.get("dep") or "").strip()
					wd = 0.0 if wd_s == "-" else (parse_amount_val(wd_s) or 0.0)
					dep = 0.0 if dep_s == "-" else (parse_amount_val(dep_s) or 0.0)
					if wd <= 0 and dep <= 0:
						pending_narr = []
						continue
					is_credit = dep > 0
					amt = dep if is_credit else wd
					tx_type = credit_type if is_credit else debit_type
					if bal is not None:
						prev_bal = bal
				else:
					amt = parse_amount_val(gd.get("amt")) or 0.0
					if amt <= 0:
						pending_narr = []
						continue
					if reverse_if_desc:
						tx_type = debit_type  # resolved after ordering segment
					else:
						is_credit = (bal - prev_bal) >= 0 if (prev_bal is not None and bal is not None) else False
						tx_type = credit_type if is_credit else debit_type
						if bal is not None:
							prev_bal = bal

				body_part = (gd.get("body") or "").strip()
				narr = " ".join(pending_narr + ([body_part] if body_part else [])) if pending_before else body_part
				pending_narr = []
				ref_part = (gd.get("ref") or "").strip()
				vdate_part = _parse_date(gd.get("vdate"), config, rule, parse_date_val, default_rule_fmt=default_rule_fmt) if gd.get("vdate") else (tx_dt if pending_before else None)
				current_item = _build_item(
					tx_dt,
					tx_type,
					amt,
					narr,
					ref_part,
					override,
					value_date=vdate_part,
					balance_after=bal,
				)
			else:
				if pending_before and (
					(header_skip_prefixes and any(up.startswith(h) for h in header_skip_prefixes))
					or (header_skip_contains and any(h in up for h in header_skip_contains))
				):
					continue
				if current_item is not None:
					current_item["narration"] += " " + ln
				elif pending_before:
					pending_narr.append(ln)

	_flush_seg()

	extracted = []
	for seg in segments:
		rows = seg["rows"]
		if reverse_if_desc:
			is_desc = len(rows) >= 2 and rows[0]["tx_date"] > rows[-1]["tx_date"]
			if not is_desc and len(rows) >= 2 and rows[0]["tx_date"] == rows[-1]["tx_date"] and seg["opening_bal"] is not None:
				ob = seg["opening_bal"]
				first_b, first_a = rows[0]["balance_after"], rows[0]["amount"]
				last_b, last_a = rows[-1]["balance_after"], rows[-1]["amount"]
				if first_b is not None and last_b is not None:
					first_ok = abs(abs(first_b - ob) - first_a) < 0.05
					last_ok = abs(abs(last_b - ob) - last_a) < 0.05
					if last_ok and not first_ok:
						is_desc = True
			ordered = list(reversed(rows)) if is_desc else rows
			p_bal = seg["opening_bal"]
			for item in ordered:
				bal = item["balance_after"]
				is_credit = (bal - p_bal) >= 0 if (p_bal is not None and bal is not None) else False
				item["tx_type"] = credit_type if is_credit else debit_type
				if bal is not None:
					p_bal = bal
			extracted.extend(ordered)
		else:
			extracted.extend(rows)

	return _finalize(extracted, pages_text, rule, meta, detected_suffixes, config, effective_section_filter, is_interest_or_charge_row, allow_post_hook=allow_post_hook)


def _run_prev_fragment_line(pages_text, rule, mappings, config, meta, helpers, allow_post_hook=True):
	clean_body, detect_page_suffix, effective_section_filter, is_interest_or_charge_row, parse_amount_val, parse_date_val, _ = helpers
	debit_type = (getattr(rule, "debit_tx_type", None) or "Expense").strip()
	credit_type = (getattr(rule, "credit_tx_type", None) or "Income").strip()
	rx = _compile_regex(config["line_regex"], config.get("regex_flags"))
	ref_regexes = _compile_ref_regexes(config)
	trail_re = _compile_regex(config["trailing_fragment_regex"]) if config.get("trailing_fragment_regex") else None
	trail_excl_re = _compile_regex(config["trailing_exclude_regex"]) if config.get("trailing_exclude_regex") else None
	trail_skip = tuple(str(h).upper() for h in (config.get("trailing_skip_contains") or []))
	prev_skip = tuple(str(h).upper() for h in (config.get("prev_skip_contains") or []))
	prev_name_re = _compile_regex(config["prev_title_name_regex"]) if config.get("prev_title_name_regex") else None
	prev_strip_re = _compile_regex(config["prev_strip_suffix_regex"]) if config.get("prev_strip_suffix_regex") else None
	require_suffix = bool(config.get("require_suffix_when_mapped", False))

	extracted = []
	detected_suffixes = []
	current_suffix = None
	last_item_suffix = None

	for page_txt in (pages_text or []):
		if not page_txt or not page_txt.strip():
			continue
		detected = detect_page_suffix(page_txt, mappings.keys() if mappings else None)
		if detected:
			if detected not in detected_suffixes:
				detected_suffixes.append(detected)
			if mappings:
				current_suffix = detected
		if require_suffix and mappings and current_suffix is None:
			continue
		override = mappings.get(current_suffix) if (mappings and current_suffix) else None
		if override and override.get("skip"):
			continue

		lines = [ln.strip() for ln in page_txt.splitlines() if ln.strip()]
		idx = 0
		while idx < len(lines):
			m = rx.match(lines[idx])
			if m:
				gd = m.groupdict()
				tx_dt = _parse_date(gd.get("date"), config, rule, parse_date_val)
				if not tx_dt:
					idx += 1
					continue
				amt = parse_amount_val(gd.get("amt"))
				if amt is None or amt <= 0:
					idx += 1
					continue
				body = clean_body(gd.get("body"))
				if idx + 1 < len(lines):
					nxt = lines[idx + 1]
					if (
						not rx.match(nxt)
						and not (trail_excl_re and trail_excl_re.match(nxt))
						and not any(h in nxt.upper() for h in trail_skip)
					):
						if (trail_re and trail_re.match(nxt)) or nxt.endswith(")"):
							body = f"{body} {nxt}".strip()
							idx += 1

				if extracted and idx > 0 and last_item_suffix == current_suffix:
					prev = lines[idx - 1]
					is_prev_fragment = (
						not rx.match(prev)
						and not prev.startswith("Page ")
						and "CKYC ID" not in prev
						and not any(h in prev.upper() for h in prev_skip)
						and not (prev.isupper() and len(prev.split()) <= 5 and "(REF#" not in prev.upper())
						and not ("(REF#" not in prev.upper() and bool(prev_name_re and prev_name_re.match(prev)))
					)
					if is_prev_fragment:
						clean_prev = prev_strip_re.sub("", prev).strip() if prev_strip_re else prev.strip()
						if clean_prev and clean_prev not in extracted[-1]["narration"]:
							extracted[-1]["narration"] = f"{extracted[-1]['narration']} {clean_prev}"[:240]
							if not extracted[-1].get("reference_no"):
								rp = _extract_ref(extracted[-1]["narration"], ref_regexes)
								if rp:
									extracted[-1]["reference_no"] = rp

				is_credit = _is_credit_match(gd, body.upper(), config, body_raw=body)
				ref_no = _extract_ref(body, ref_regexes)
				extracted.append(_build_item(tx_dt, credit_type if is_credit else debit_type, amt, body[:240], ref_no, override))
				last_item_suffix = current_suffix
			idx += 1

	return _finalize(extracted, pages_text, rule, meta, detected_suffixes, config, effective_section_filter, is_interest_or_charge_row, allow_post_hook=allow_post_hook)


def extract_rows_with_config(pages_text, rule, mappings, config, meta=None, helpers=None, allow_post_hook=True):
	"""Run the declarative JSON parser engine for `config` against `pages_text`."""
	h = helpers if helpers is not None else _get_helpers()
	mode = (config.get("mode") or "line_regex").lower()
	if mode == "multiline_block":
		return _run_multiline_block(pages_text, rule, mappings, config, meta, h, allow_post_hook=allow_post_hook)
	if mode == "running_balance":
		return _run_running_balance(pages_text, rule, mappings, config, meta, h, allow_post_hook=allow_post_hook)
	if mode == "prev_fragment_line":
		return _run_prev_fragment_line(pages_text, rule, mappings, config, meta, h, allow_post_hook=allow_post_hook)
	if mode == "line_regex":
		return _run_line_regex(pages_text, rule, mappings, config, meta, h, allow_post_hook=allow_post_hook)
	raise ValueError(f"Unsupported parser mode: {mode}")


def extract_rows_by_key(parser_key, pages_text, rule, mappings, meta=None, helpers=None, family_group=None):
	"""Load JSON config `parser_key` (DB tenant > DB global > built-in) and execute it."""
	key = str(parser_key or "").strip().lower()
	db_cfg = None if key.startswith("_") else _load_db_template_config(key, family_group=family_group)
	if isinstance(db_cfg, dict):
		return extract_rows_with_config(pages_text, rule, mappings, db_cfg, meta=meta, helpers=helpers, allow_post_hook=False)
	cfg = load_parser_config(key, family_group=family_group)
	return extract_rows_with_config(pages_text, rule, mappings, cfg, meta=meta, helpers=helpers, allow_post_hook=True)


def extract_cc_meta_from_config(pages_text, config=None):
	"""Extract `{statement_date, due_date, total_amount_due}` using `_cc_meta.json` rules."""
	if not pages_text:
		return None
	cfg = config if config is not None else load_parser_config("_cc_meta")
	date_tok_re = _compile_regex(cfg["date_token_regex"])
	amt_tok_re = _compile_regex(cfg["amount_token_regex"])
	stmt_inline_re = _compile_regex(cfg["statement_date_inline_regex"], ["IGNORECASE"])
	stmt_end_re = _compile_regex(cfg["statement_date_end_regex"], ["IGNORECASE"])
	au_period_re = _compile_regex(cfg["au_period_end_regex"])
	due_inline_re = _compile_regex(cfg["due_date_inline_regex"], ["IGNORECASE"])
	due_skip = tuple(s.lower() for s in (cfg.get("due_date_skip_contains") or []))
	total_inline_re = _compile_regex(cfg["total_due_inline_regex"], ["IGNORECASE"])
	prev_total_re = _compile_regex(cfg["prev_total_regex"], ["IGNORECASE"])
	total_label_re = _compile_regex(cfg["total_due_label_regex"], ["IGNORECASE"])
	total_skip_next_re = _compile_regex(cfg["total_due_skip_next_regex"], ["IGNORECASE"])
	date_fmts = cfg.get("date_formats") or []

	def _pdate(raw):
		s = re.sub(r"\s+", " ", (raw or "").strip().replace(",", ""))
		for fmt in date_fmts:
			try:
				return datetime.strptime(s, fmt).date().isoformat()
			except ValueError:
				continue
		return ""

	def _pamt(raw):
		try:
			return round(float((raw or "").replace(",", "").strip()), 2)
		except ValueError:
			return None

	head_text = "\n".join((pages_text or [])[:2])
	lines = [ln.strip() for ln in head_text.splitlines() if ln.strip()]
	stmt_date = ""
	due_date = ""
	total_due = None

	for i, ln in enumerate(lines):
		low = ln.lower()
		if not stmt_date:
			m = stmt_inline_re.search(ln)
			if m:
				stmt_date = _pdate(m.group(1))
			elif stmt_end_re.search(ln) and "after" not in low and "till" not in low and i + 1 < len(lines):
				nxt_dates = [d for d in (_pdate(x) for x in date_tok_re.findall(lines[i + 1])) if d]
				if nxt_dates:
					stmt_date = nxt_dates[-1]
			else:
				m_au = au_period_re.search(ln)
				if m_au and "credit card ending" in low:
					stmt_date = _pdate(m_au.group(1))

		if "payment due date" in low and "statement generation date" in low and i + 1 < len(lines):
			nxt_dates = [d for d in (_pdate(x) for x in date_tok_re.findall(lines[i + 1])) if d]
			if len(nxt_dates) >= 2:
				due_date = due_date or nxt_dates[-2]
				stmt_date = stmt_date or nxt_dates[-1]
			amts = amt_tok_re.findall(date_tok_re.sub(" ", lines[i + 1]))
			if total_due is None and amts:
				total_due = _pamt(amts[0])
			continue

		if not due_date and "due date" in low and not any(s in low for s in due_skip):
			m_inline = due_inline_re.search(ln)
			if m_inline:
				cand = _pdate(m_inline.group(1))
				if cand:
					due_date = cand
			elif i + 1 < len(lines):
				nxt_dates = [d for d in (_pdate(x) for x in date_tok_re.findall(lines[i + 1])) if d]
				if nxt_dates:
					due_date = nxt_dates[-1]

		if total_due is None:
			is_prev = bool(prev_total_re.search(ln))
			m_amt = total_inline_re.search(ln)
			if m_amt and not is_prev:
				total_due = _pamt(m_amt.group(1))
			elif total_label_re.search(ln) and not is_prev and "avoid" not in low and "needs to be paid" not in low:
				for j in range(i + 1, min(i + 3, len(lines))):
					cand_ln = lines[j]
					if total_skip_next_re.search(cand_ln):
						continue
					amts = amt_tok_re.findall(cand_ln)
					if amts:
						total_due = _pamt(amts[-1])
						break

	if not stmt_date and not due_date and total_due is None:
		return None
	return {"statement_date": stmt_date, "due_date": due_date, "total_amount_due": total_due}
