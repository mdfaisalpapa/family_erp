import frappe
from frappe.desk.doctype.tag.tag import DocTags
from frappe.utils import cstr


def parse_tags(raw, split_newlines=False):
	"""Parse a comma-separated string or sequence into a deduplicated list of tags."""
	if not raw:
		return []
	if isinstance(raw, (list, tuple)):
		parts = []
		for x in raw:
			txt = cstr(x).replace("\r\n", "\n")
			if split_newlines:
				txt = txt.replace("\n", ",")
			parts.extend(part.strip() for part in txt.split(","))
	else:
		txt = cstr(raw).replace("\r\n", "\n")
		if split_newlines:
			txt = txt.replace("\n", ",")
		parts = [part.strip() for part in txt.split(",")]
	out = []
	for p in parts:
		if p and p not in out:
			out.append(p)
	return out


def apply_tags_to_doc(doctype, docname, tags_raw):
	"""Add tags to a document and return the updated deduplicated tag list."""
	tag_list = parse_tags(tags_raw)
	if not docname or not tag_list:
		return []
	doc_tags = DocTags(doctype)
	for clean in tag_list:
		doc_tags.add(docname, clean)
	return parse_tags(doc_tags.get_tags(docname))
